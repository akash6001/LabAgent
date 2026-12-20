"""Isolated SDK boundary tests. Never create a real client or session."""

import asyncio
import math
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from hebbian_rua.client.contract.server_api import JobRunCompleted, UnixNanos

from labagent import native
from labagent.arm import ArmError
from labagent.native import SPEED, NativeTools


def state(opening=0.5):
    return NS(
        arm="assigned",
        controller="ik",
        measured_joints=[0.0] * 5,
        gripper_opening=opening,
        sampled_unix_nano=UnixNanos(str(time.time_ns())),
        mode="holding",
        active_command=None,
        last_command=None,
        revision=21,
        interlocks=[],
        fault=None,
        active_trip=None,
        recovery_issue=None,
        rest_pose=[0.0] * 5,
        tool=NS(position=[0.25, 0.0, 0.15], quaternion=[0.0, 0.0, 0.0, 1.0]),
    )


def result(call, data=None):
    completion = NS(outcome="completed", gripper=NS(kind="reached"))
    record = NS(command=NS(), phase=NS(kind="finished", completion=completion))
    run = NS(id="run", phase=JobRunCompleted(), steps=[[NS(record=record)]])
    return NS(
        call=call,
        data=data,
        job_run=run,
        refusal=None,
        motion_outcome_uncertain=False,
        interrupted=False,
        halt=False,
        is_error=False,
    )


@pytest.fixture
def bench(monkeypatch):
    @asynccontextmanager
    async def fake_session(**kwargs):
        assert kwargs == {"client": "LabAgent", "record": True}
        yield

    client = NS(
        session=fake_session,
        state=AsyncMock(return_value=NS(max_joint_speed=2.5, joint_names=list("abcde"))),
    )
    arm = NS(state=AsyncMock(side_effect=state), name="assigned")
    sdk = NS(execute_one=AsyncMock(), cancel_active_jobs=AsyncMock())

    async def respond(call, **options):
        if call.name == "observe_robot":
            return result(call, {"joint_names": ["a"] * 5, "cameras": {"test": b"omitted"}})
        if call.name == "preview_pose":
            pose = {
                "position": [0.25, 0.0, 0.16],
                "joints": [0.01] * 5,
                "quaternion": [0.0, 0.0, 0.0, 1.0],
                "position_error_meters": 0.0,
            }
            outcome = {"kind": "projected", "within_tolerance": True, "pose": pose}
            answer = {"status": "projected", "projection": {"outcome": outcome}}
            return result(call, {"results": [{"answer": answer}]})
        return result(call)

    sdk.execute_one.side_effect = respond

    @asynccontextmanager
    async def fake_connection():
        yield client, arm, {"robot": "robot", "arm_id": "hardware"}, True

    monkeypatch.setattr(native, "connection", fake_connection)
    monkeypatch.setattr(native, "_tools", lambda *_: sdk)
    return NativeTools(), arm, sdk


def job(*steps):
    return {"purpose": "short movement", "steps": list(steps)}


pose = {"goal": {"position_mm": [250, 0, 160], "orientation": {"quaternion": [0.0, 0.0, 0.0, 1.0]}}}
grip = {"gripper_opening": 0.6}


async def test_observe_and_planning_have_no_motion(bench):
    tools, _, sdk = bench
    info = await tools.read("observe_robot", {})
    assert info["xyz_mm"] == [250.0, 0.0, 150.0] and "cameras" not in info
    review = await tools.prepare("run_job", job(pose))
    assert review["preview"][0]["xyz_mm"] == [250.0, 0.0, 160.0]
    assert [item.args[0].name for item in sdk.execute_one.await_args_list] == [
        "observe_robot",
        "preview_pose",
    ]


async def test_current_observation_uses_feedback_without_an_sdk_observation(bench):
    tools, arm, sdk = bench
    info = await tools.read("observe_robot", {"source": "current"})
    assert info["joint_names"] == list("abcde")
    assert info["xyz_mm"] == [250.0, 0.0, 150.0] and info["opening"] == 0.5
    arm.state.assert_awaited_once()
    sdk.execute_one.assert_not_called()
    async with native.connection() as (client, *_):
        client.state.assert_awaited_once()
    await tools.read("observe_robot", {"source": "current", "extra": True})
    sdk.execute_one.assert_awaited_once()


@pytest.mark.parametrize("axis,delta", [(0, 35), (1, -35), (2, 2), (2, -20), (0, 20)])
async def test_relative_translation_uses_one_measured_pose_and_preserves_orientation(bench, axis, delta):
    tools, arm, sdk = bench
    start = state()
    start.tool.position = [0.125, -0.025, 0.21]
    start.tool.quaternion = [0.0, 0.0, 0.6, 0.8]
    arm.state.side_effect = [start, start]
    target = [125.0, -25.0, 210.0]
    target[axis] += delta
    goal = {"position_mm": target, "orientation": {"quaternion": start.tool.quaternion}}
    respond = sdk.execute_one.side_effect

    async def preview(call):
        assert call.name == "preview_pose"
        assert call.arguments["poses"] == [{"pose": {**goal, SPEED: native.MAX_SPEED}}]
        reply = await respond(call)
        projected = reply.data["results"][0]["answer"]["projection"]["outcome"]["pose"]
        projected.update(position=[n / 1000 for n in target], quaternion=start.tool.quaternion)
        return reply

    sdk.execute_one.side_effect = preview
    plan = await tools.prepare_translation(axis, delta)
    assert plan["name"] == "run_job" and plan["args"]["steps"] == [{"goal": goal}]
    assert plan["preview"][0]["xyz_mm"] == target
    assert plan["xyz_mm"] == [125.0, -25.0, 210.0]
    assert arm.state.await_count == 2
    sdk.execute_one.assert_awaited_once()


@pytest.mark.parametrize(
    "axis,delta",
    [
        (-1, 2),
        (3, 2),
        (True, 1),
        (0.0, 5),
        (0, False),
        (2, 20),
        (1, 0),
        (2, -35.001),
        (0, 36),
        (0, math.nan),
        (0, math.inf),
        (0, "5"),
    ],
)
async def test_invalid_or_reserved_translation_never_reaches_robot(bench, axis, delta):
    tools, arm, sdk = bench
    with pytest.raises(ArmError):
        await tools.prepare_translation(axis, delta)
    arm.state.assert_not_called()
    sdk.execute_one.assert_not_called()


async def test_translation_uses_normal_preview_and_unchanged_checks(bench):
    tools, arm, sdk = bench
    with pytest.raises(ArmError, match="target error"):
        await tools.prepare_translation(2, 2)  # mocked RUA projects +10 mm
    changed = state()
    changed.revision += 1
    arm.state.side_effect = [state(), changed]
    with pytest.raises(ArmError, match="changed"):
        await tools.prepare_translation(2, 10)
    assert [entry.args[0].name for entry in sdk.execute_one.await_args_list] == ["preview_pose"] * 2


async def test_translation_is_a_single_use_normal_job(bench):
    tools, arm, sdk = bench
    plan = await tools.prepare_translation(2, 10)
    final = state()
    final.tool.position[2] = 0.16
    arm.state.side_effect = [state(), final]
    info = await tools.execute("run_job", plan["args"], plan, lambda: None)
    assert info["completed"] and info["xyz_mm"] == [250, 0, 160]
    with pytest.raises(ArmError, match="No active"):
        await tools.execute("run_job", plan["args"], plan, lambda: None)
    assert [entry.args[0].name for entry in sdk.execute_one.await_args_list] == [
        "preview_pose",
        "run_job",
    ]
    assert sdk.execute_one.await_args.kwargs == {"expected_revision": 21}


@pytest.mark.parametrize(
    "args",
    [
        job(),
        job(grip, grip),
        job({**grip, **pose}),
        job({"gripper_opening": 1.2}),
        job({"gripper_opening": 0.601}),
        job({"gripper_opening": 0.399}),
        job({"gripper_opening": math.nan}),
        job({**pose, SPEED: 40}),
        job({**pose, "waypoints": [pose]}),
        job({"goal": {"joints_degrees": [45, 0, 0, 0, 0]}}),
        job({"goal": {"position_mm": [250, 0, 20], "orientation": {}}}),
        job({**pose, "unknown": None}),
    ],
)
async def test_unsafe_steps_refused_without_dispatch(bench, args):
    tools, _, sdk = bench
    with pytest.raises(ArmError):
        await tools.prepare("run_job", args)
    sdk.execute_one.assert_not_called()


async def test_plan_is_immutable_and_single_use(bench):
    tools, _, sdk = bench
    review = await tools.prepare("run_job", job(grip))
    review["preview"][0]["gripper_opening"] = 1.0
    with pytest.raises(ArmError, match="differs"):
        await tools.execute("run_job", job(grip), review, lambda: None)
    with pytest.raises(ArmError, match="No active"):
        await tools.execute("run_job", job(grip), review, lambda: None)
    sdk.execute_one.assert_not_called()


async def test_stopped_plan_never_dispatches(bench):
    tools, arm, sdk = bench
    arm.state.side_effect = lambda: state(0.98)
    review = await tools.prepare("rehome", {})
    assert "Fully open" in review["preview"][0]["gripper"]
    await tools.stop()
    with pytest.raises(ArmError):
        await tools.execute("rehome", {}, review, lambda: None)
    sdk.execute_one.assert_not_called()


async def test_unchanged_grip_and_revision_required(bench):
    tools, arm, sdk = bench
    review = await tools.prepare("run_job", job(grip))
    stale = state()
    stale.revision += 1
    arm.state.side_effect = [stale]
    with pytest.raises(ArmError, match="changed"):
        await tools.execute("run_job", job(grip), review, lambda: None)
    sdk.execute_one.assert_not_called()


async def test_single_direct_gripper_call(bench):
    tools, arm, sdk = bench
    review = await tools.prepare("run_job", job(grip))
    final = state()
    final.gripper_opening = 0.6
    arm.state.side_effect = [state(), final]
    outcome = await tools.execute("run_job", job(grip), review, lambda: None)
    assert outcome["opening"] == 0.6 and outcome["completed"]
    sdk.execute_one.assert_awaited_once()
    sent = sdk.execute_one.await_args
    assert sent.kwargs == {"expected_revision": 21}
    assert sent.args[0].arguments["steps"] == [{**grip, SPEED: 10}]


async def test_expired_plan_cannot_move(bench, monkeypatch):
    tools, _, sdk = bench
    monkeypatch.setattr(native, "MAX_PLAN_SECONDS", 0)
    prepared = await tools.prepare("run_job", job(grip))
    with pytest.raises(ArmError, match="expired"):
        await tools.execute("run_job", job(grip), prepared, lambda: None)
    sdk.execute_one.assert_not_called()


async def test_recheck_increment_at_submission(bench):
    tools, arm, sdk = bench
    prepared = await tools.prepare("run_job", job(grip))
    arm.state.side_effect = lambda: state(0.49)
    with pytest.raises(ArmError, match="0.10"):
        await tools.execute("run_job", job(grip), prepared, lambda: None)
    sdk.execute_one.assert_not_called()


@pytest.mark.parametrize("feedback", [None, NS(kind="stopped_short")])
async def test_unconfirmed_jaw_prevents_followup_release_after_stop(bench, feedback):
    tools, _, sdk = bench
    close = job({"gripper_opening": 0.47})
    prepared = await tools.prepare("run_job", close)

    async def contact(call, **kwargs):
        response = result(call)
        response.job_run.steps[0][0].record.phase.completion.gripper = feedback
        return response

    sdk.execute_one.side_effect = contact
    with pytest.raises(ArmError, match="jaw completion|stopped short"):
        await tools.execute("run_job", close, prepared, lambda: None)
    with pytest.raises(ArmError, match="Jaw status uncertain"):
        await tools.prepare("run_job", job(grip))
    assert [item.args[0].name for item in sdk.execute_one.await_args_list] == ["run_job", "stop"]


async def test_external_contact_prevents_release(bench):
    tools, arm, sdk = bench
    current = state()
    completion = NS(outcome="completed", gripper=NS(kind="stopped_short"))
    current.last_command = NS(command=NS(kind="gripper"), phase=NS(completion=completion))
    arm.state.side_effect = [current]
    with pytest.raises(ArmError, match="stopped short"):
        await tools.prepare("run_job", job(grip))
    arm.state.side_effect = state
    with pytest.raises(ArmError, match="Jaw status uncertain"):
        await tools.prepare("run_job", job(grip))
    sdk.execute_one.assert_not_called()

    def opened():
        current = state(0.99)
        completion = NS(outcome="completed", gripper=NS(kind="reached"))
        current.last_command = NS(command=NS(kind="gripper"), phase=NS(completion=completion))
        return current

    arm.state.side_effect = opened
    await tools.prepare("run_job", job({"gripper_opening": 0.94}))
    sdk.execute_one.assert_not_called()


@pytest.mark.parametrize(
    "opening,home",
    [(0.97, [0] * 5), (1.03, [0] * 5), (1, [16, 0, 0, 0, 0]), (1, [5] * 5)],
)
async def test_rehome_requires_fully_open_jaw_and_short_path(bench, opening, home):
    tools, arm, sdk = bench
    current = state(opening)
    current.rest_pose = list(map(math.radians, home))
    arm.state.side_effect = [current]
    with pytest.raises(ArmError, match="fully open|total travel"):
        await tools.prepare("rehome", {})
    sdk.execute_one.assert_not_called()


async def test_rehome_rechecks_jaw_at_submission(bench):
    tools, arm, sdk = bench
    arm.state.side_effect = lambda: state(0.985)
    prepared = await tools.prepare("rehome", {})
    arm.state.side_effect = lambda: state(0.975)
    with pytest.raises(ArmError, match="fully open"):
        await tools.execute("rehome", {}, prepared, lambda: None)
    sdk.execute_one.assert_not_called()


async def test_rehome_rejects_controller_speed_change(bench):
    tools, arm, sdk = bench
    arm.state.side_effect = lambda: state(1.0)
    prepared = await tools.prepare("rehome", {})
    async with native.connection() as (client, *_):
        client.state.return_value.max_joint_speed = 2.3
    with pytest.raises(ArmError, match="speed cap changed"):
        await tools.execute("rehome", {}, prepared, lambda: None)
    sdk.execute_one.assert_not_called()


async def test_rehome_near_saved_pose_with_open_jaw(bench):
    tools, arm, sdk = bench

    def initial():
        current = state(0.995)
        current.measured_joints[0] = math.radians(12)
        return current

    arm.state.side_effect = initial
    prepared = await tools.prepare("rehome", {})
    arm.state.side_effect = [initial(), state(1)]
    outcome = await tools.execute("rehome", {}, prepared, lambda: None)
    assert outcome["completed"]
    sdk.execute_one.assert_awaited_once()
    assert sdk.execute_one.await_args.args[0].name == "rehome"


async def test_camera_loss_cancels_and_brakes(bench):
    tools, _, sdk = bench
    review = await tools.prepare("run_job", job(grip))
    begun = asyncio.Event()

    async def interrupted(call, **options):
        if call.name == "run_job":
            begun.set()
            await asyncio.Event().wait()
        return result(call)

    def guard():
        if begun.is_set():
            raise ArmError("Camera lost")

    sdk.execute_one.side_effect = interrupted
    with pytest.raises(ArmError, match="Camera lost"):
        await tools.execute("run_job", job(grip), review, guard)
    sdk.cancel_active_jobs.assert_awaited_once()
    assert [item.args[0].name for item in sdk.execute_one.await_args_list] == ["run_job", "stop"]
