"""Transport boundary and safety checks. No robot connection or simulated physics."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from hebbian_rua.client.contract.server_api import (
    JobRunCompleted,
    JobRunStopped,
    PosePreviewBatchResponse,
    UncertainAdmission,
    UnixNanos,
)

from labagent import arm, teach
from labagent.arm import POSES, Arm, ArmError, Profile, check_state
from labagent.teach import Teacher

IDENTITY = {"server": "https://cloud.invalid", "robot": "abc", "arm": "assigned", "arm_id": "123"}
POSE = {name: [i / 8] * 5 for i, name in enumerate(POSES)}
POSE["tilt"][4] = POSE["above"][4] - 0.25


def sample(pose="home", opening=0.8):
    return SimpleNamespace(
        measured_joints=POSE[pose],
        gripper_opening=opening,
        sampled_unix_nano=UnixNanos(str(time.time_ns())),
        mode="holding",
        revision=3,
        interlocks=[],
        active_command=None,
        fault=None,
        active_trip=None,
        recovery_issue=None,
    )


@pytest.fixture
def cloud(monkeypatch):
    client = SimpleNamespace(
        list_robots=AsyncMock(), resolve_arm_name=AsyncMock(), arm=lambda name: name
    )

    @asynccontextmanager
    async def connect(**kwargs):
        yield client

    monkeypatch.setenv("RUA_API_URL", IDENTITY["server"])
    monkeypatch.setenv("RUA_ROBOT", IDENTITY["robot"])
    monkeypatch.setenv("RUA_ARM", IDENTITY["arm"])
    monkeypatch.setattr(arm, "_token", AsyncMock(return_value="offline"))
    monkeypatch.setattr("hebbian_rua.RuaClient", connect)
    return client


async def test_assignment_reads_overlap_and_still_match_hardware(cloud):
    inventory, state = asyncio.Event(), asyncio.Event()

    async def list_robots():
        inventory.set()
        await state.wait()
        device = SimpleNamespace(role="assigned", id="123", feedback_fresh=True)
        return [SimpleNamespace(id="abc", arms=[device], can_control=False)]

    async def resolve_arm_name(name):
        state.set()
        await inventory.wait()
        return name

    cloud.list_robots.side_effect = list_robots
    cloud.resolve_arm_name.side_effect = resolve_arm_name
    async with asyncio.timeout(1), arm.connection() as (client, name, identity, control):
        assert client is cloud and name == "assigned" and identity == IDENTITY and not control
    cloud.list_robots.assert_awaited_once()
    cloud.resolve_arm_name.assert_awaited_once_with("assigned")
    cloud.resolve_arm_name.side_effect = None
    cloud.resolve_arm_name.return_value = "other"
    with pytest.raises(ArmError, match="no longer includes"):
        async with arm.connection():
            pytest.fail("An unmatched role must never be exposed.")


async def test_discovery_failure_cancels_the_other_read_before_closing(cloud):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def list_robots():
        await started.wait()
        raise OSError("private connection details")

    async def resolve_arm_name(name):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    cloud.list_robots.side_effect = list_robots
    cloud.resolve_arm_name.side_effect = resolve_arm_name
    with pytest.raises(ArmError, match="communication failed") as error:
        async with asyncio.timeout(1), arm.connection():
            pytest.fail("A failed lookup cannot authorize an arm.")
    assert cancelled.is_set() and "private" not in str(error.value)


@pytest.fixture
def device(tmp_path, monkeypatch):
    controller = SimpleNamespace(
        state=AsyncMock(side_effect=sample),
        joint_names=["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll"],
        start_job=AsyncMock(),
        stop=AsyncMock(return_value=SimpleNamespace(completed=True)),
    )

    @asynccontextmanager
    async def session(**kwargs):
        assert kwargs == {"client": "LabAgent", "record": True}
        yield

    @asynccontextmanager
    async def connection():
        client = SimpleNamespace(session=session, state=AsyncMock(return_value=controller))
        yield client, controller, IDENTITY, True

    monkeypatch.setattr(arm, "connection", connection)
    monkeypatch.setattr(teach, "connection", connection)
    return Arm(tmp_path / "arm.json"), controller


def save_profile(robot, **changes):
    fields = dict(
        **IDENTITY, poses=POSE, opened=0.8, close=0.23, held_min=0.25, held_max=0.33, dwell=0.0
    )
    fields.update(changes)
    robot.path.write_text(Profile(**fields).model_dump_json())


def completed():
    record = SimpleNamespace(
        command_id="lift-command",
        command=SimpleNamespace(),
        phase=SimpleNamespace(kind="finished", completion=SimpleNamespace(outcome="completed")),
    )
    return SimpleNamespace(phase=JobRunCompleted(), steps=[[SimpleNamespace(record=record)]])


async def test_read_only_teaching_and_profile_validation(device, monkeypatch):
    robot, controller = device
    teacher = Teacher(robot.path)
    assert teacher.status()["next"] == "home"
    with pytest.raises(ArmError):
        await teacher.record("tilt")
    with pytest.raises(ArmError):
        teacher.save(0.21, 0.24, 0.35)
    frames = [
        sample(name, 0.3 if name in {"lift", "above", "tilt"} else 0.8) for name in (*POSES, "home")
    ]
    monkeypatch.setattr(teach, "_sample", AsyncMock(side_effect=frames))
    for name in (*POSES, "return"):
        await teacher.record(name)
    assert teacher.status()["next"] is None
    with pytest.raises(ArmError):
        teacher.save(0.1, 0.12, 0.14)
    teacher.save(0.23, 0.25, 0.34)
    assert teacher.status()["saved"]
    assert (await robot.probe())["ready"]
    with pytest.raises(ArmError):
        teacher.save(0.23, 0.25, 0.34)
    teacher.reset()
    assert teacher.status()["poses"] == [] and robot.path.exists()
    controller.start_job.assert_not_called()


async def test_probe_without_profile_reports_not_ready(device):
    robot, controller = device
    info = await robot.probe()
    assert not info["ready"] and info["arm"] == "assigned"
    with pytest.raises(ArmError, match="profile"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


@pytest.mark.parametrize("change", [0.25, 0.0, -arm.TOLERANCE])
async def test_wrong_or_ambiguous_tilt_rejected_at_capture_and_load(device, monkeypatch, change):
    robot, controller = device
    teacher = Teacher(robot.path)
    frames = [sample(name, 0.3 if name in {"lift", "above", "tilt"} else 0.8) for name in POSES]
    wrong = [*POSE["tilt"][:4], POSE["above"][4] + change]
    frames[-1].measured_joints = wrong
    monkeypatch.setattr(teach, "_sample", AsyncMock(side_effect=frames))
    for name in POSES[:-1]:
        await teacher.record(name)
    with pytest.raises(ArmError, match="clockwise"):
        await teacher.record("tilt")
    assert teacher.status()["next"] == "tilt"
    save_profile(robot)
    saved = json.loads(robot.path.read_text())
    saved["poses"]["tilt"] = wrong
    robot.path.write_text(json.dumps(saved))
    info = await robot.probe()
    assert not info["ready"] and "clockwise" in info["reason"]
    with pytest.raises(ArmError, match="clockwise"):
        await robot.pour(AsyncMock())
    assert json.loads(robot.path.read_text())["poses"]["tilt"] == wrong
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


async def test_unrecognized_wrist_joint_order_blocks_pour(device):
    robot, controller = device
    save_profile(robot)
    controller.joint_names.reverse()
    info = await robot.probe()
    assert not info["ready"] and "wrist_roll" in info["reason"]
    with pytest.raises(ArmError, match="wrist_roll"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_not_called()


def test_tilt_monitor_rejects_wrist_reversal_after_making_progress():
    profile = SimpleNamespace(poses=POSE, held_min=0.25, held_max=0.33)
    above = sample("above", 0.3)
    monitor = arm._tilt_monitor(above, profile)
    turning = sample("above", 0.3)
    turning.measured_joints = [*POSE["above"][:4], POSE["above"][4] - 0.15]
    monitor(turning)
    with pytest.raises(ArmError, match="Wrist reversed"):
        monitor(above)


async def test_wrong_hardware_disabled_or_displaced_arm_refused(device):
    robot, controller = device
    save_profile(robot, arm_id="changed")
    with pytest.raises(ArmError):
        await robot.pour(AsyncMock())
    save_profile(robot)
    state = sample()
    state.mode = "disabled"
    controller.state.side_effect = [state, sample("tilt")]
    for _ in range(2):
        with pytest.raises(ArmError):
            await robot.pour(AsyncMock())
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


def test_telemetry_guard():
    for key, value in (
        ("measured_joints", [float("nan")] * 5),
        ("gripper_opening", None),
        ("interlocks", ["blocked"]),
        ("sampled_unix_nano", UnixNanos("12345")),
        ("sampled_unix_nano", None),
    ):
        state = sample()
        setattr(state, key, value)
        with pytest.raises(ArmError):
            check_state(state)


async def test_interrupt_during_admission_brakes_and_blocks_next_step(device):
    robot, controller = device
    save_profile(robot)

    async def interrupted(*_, **kwargs):
        assert kwargs["expected_revision"] == 3
        await robot.stop()
        return SimpleNamespace(id="pending")

    controller.start_job.side_effect = interrupted
    with pytest.raises(ArmError, match="Interrupted"):
        await robot.pour(AsyncMock())
    assert controller.stop.await_count == 2
    controller.start_job.assert_awaited_once()


async def test_lost_grip_prevents_lift(device):
    robot, controller = device
    save_profile(robot)
    controller.start_job.return_value = SimpleNamespace(
        id="job", wait=AsyncMock(return_value=completed())
    )
    # Fresh, recorded-state-shaped responses in order of SDK reads. Closing on
    # nothing reaches the close command, outside the loaded opening band.
    controller.state.side_effect = [
        sample(),
        sample(),
        sample("approach"),
        sample("approach"),
        sample("grasp"),
        sample("grasp"),
        sample("grasp", 0.23),
        sample("grasp", 0.23),
        sample("grasp", 0.23),
    ]
    with pytest.raises(ArmError, match="Grip"):
        await robot.pour(AsyncMock())
    assert controller.start_job.await_count == 3
    controller.stop.assert_awaited_once()


async def test_guard_blocks_before_submission(device):
    robot, controller = device
    save_profile(robot)

    def guard():
        if controller.state.await_count >= 2:
            raise ArmError("Camera obscured")

    with pytest.raises(ArmError, match="Camera obscured"):
        await robot.pour(AsyncMock(), guard=guard)
    controller.start_job.assert_not_called()


async def test_fixed_sequence_and_revision_fence(device):
    robot, controller = device
    save_profile(robot)
    controller.start_job.return_value = SimpleNamespace(
        id="job", wait=AsyncMock(return_value=completed())
    )
    stages = [
        ("approach", 0.8),
        ("grasp", 0.8),
        ("close", 0.3),
        ("lift", 0.3),
        ("above", 0.3),
        ("tilt", 0.3),
        ("above", 0.3),
        ("lift", 0.3),
        ("grasp", 0.3),
        ("release", 0.8),
        ("approach", 0.8),
        ("home", 0.8),
    ]
    frames = [sample()]
    for stage, opening in stages:
        frames.append(frames[-1])
        pose = "grasp" if stage in {"close", "release"} else stage
        frames.append(sample(pose, opening))
    controller.state.side_effect = frames
    progress = AsyncMock()
    await robot.pour(progress)
    assert [call.args[0] for call in progress.await_args_list] == [stage for stage, _ in stages]
    jobs = controller.start_job.await_args_list
    assert all(call.kwargs["expected_revision"] == 3 for call in jobs)
    assert jobs[2].args[0][0].gripper_opening == 0.23
    assert jobs[4].args[0][0].goal.joints == POSE["above"]
    assert jobs[5].args[0][0].goal.joints == POSE["tilt"]
    assert jobs[5].args[0][0].goal.joints[4] < jobs[4].args[0][0].goal.joints[4]
    assert jobs[6].args[0][0].goal.joints == POSE["above"]
    assert jobs[9].args[0][0].gripper_opening == 0.8
    controller.stop.assert_not_called()


async def test_accepted_job_does_not_imply_success(device):
    robot, controller = device
    save_profile(robot)
    controller.start_job.return_value = SimpleNamespace(
        id="stopped", wait=AsyncMock(return_value=SimpleNamespace(phase=None))
    )
    with pytest.raises(ArmError, match="stopped"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_awaited_once()
    controller.stop.assert_awaited_once()


def gap():
    state = sample()
    state.sampled_unix_nano = UnixNanos(str(time.time_ns() - 1_700_000_000))
    state.mode = "faulted"
    state.fault = "No feedback for 1.7 s; the arm's state is not live"
    return state


async def test_probe_waits_for_two_distinct_fresh_frames_after_gap(device):
    robot, controller = device
    save_profile(robot)
    first = sample()
    controller.state.side_effect = [gap(), first, first, sample()]
    assert (await robot.probe())["ready"]
    assert controller.state.await_count == 4
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


async def test_preflight_rejects_unrecovered_feedback(device, monkeypatch):
    robot, controller = device
    save_profile(robot)
    monkeypatch.setattr(arm, "RECOVERY_SECONDS", 0.08)
    controller.state.side_effect = gap
    with pytest.raises(ArmError, match="Stale feedback persisted"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("revision", 4),
        ("measured_joints", POSE["tilt"]),
        ("gripper_opening", 0.2),
        ("active_trip", "trip"),
        ("fault", "temperature"),
        ("interlocks", ["offline"]),
        ("active_command", "other"),
        ("mode", "moving"),
    ],
)
async def test_recovery_requires_unchanged_and_stable_hold(device, field, value):
    robot, controller = device
    save_profile(robot)
    changed = sample()
    setattr(changed, field, value)
    controller.state.side_effect = [gap(), sample(), changed]
    with pytest.raises(ArmError):
        await robot.pour(AsyncMock())
    controller.start_job.assert_not_called()


async def test_completed_job_rechecks_feedback_without_resubmitting(device):
    robot, controller = device
    save_profile(robot)
    controller.start_job.return_value = SimpleNamespace(
        id="job", wait=AsyncMock(return_value=completed())
    )
    controller.state.side_effect = [
        sample(),
        sample(),
        gap(),
        sample("approach"),
        sample("approach"),
        sample("approach"),
        sample("approach"),
    ]
    progress = AsyncMock(side_effect=ArmError("Operator paused at approach"))
    with pytest.raises(ArmError, match="Operator paused"):
        await robot.pour(progress)
    progress.assert_awaited_once_with("approach")
    controller.start_job.assert_awaited_once()


async def test_gap_during_motion_brakes_without_waiting_for_recovery(device):
    robot, controller = device
    save_profile(robot)
    controller.start_job.return_value = SimpleNamespace(id="active", wait=asyncio.Event().wait)
    controller.state.side_effect = [sample(), sample(), gap(), sample(), sample()]
    with pytest.raises(ArmError, match="Stale arm feedback"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_awaited_once()
    controller.stop.assert_awaited_once()


async def test_gap_while_tilted_is_never_waited_out(device):
    _, controller = device
    controller.state.side_effect = [gap(), sample(), sample()]
    with pytest.raises(ArmError, match="Stale arm feedback"):
        await arm._stationary(controller, tilted=True)
    controller.state.assert_awaited_once()


async def test_uncertain_admission_has_actionable_error_and_no_retry(device):
    robot, controller = device
    save_profile(robot)
    phase = JobRunStopped(failure=UncertainAdmission(detail="disconnected", step=0))
    controller.start_job.return_value = SimpleNamespace(
        id="abc", wait=AsyncMock(return_value=SimpleNamespace(phase=phase, steps=[]))
    )
    with pytest.raises(ArmError, match="abc.*Admission unknown.*may have moved"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_awaited_once()
    controller.stop.assert_awaited_once()


@pytest.mark.parametrize("field", ["pose_limited", "path_limited"])
def test_limited_move_cannot_count_as_arrival(field):
    record = SimpleNamespace(
        command=SimpleNamespace(**{field: object()}), phase=SimpleNamespace(kind="finished")
    )
    result = SimpleNamespace(phase=JobRunCompleted(), steps=[[SimpleNamespace(record=record)]])
    with pytest.raises(ArmError, match="limited"):
        arm._check_result(result, "above", "job-14")


async def test_unknown_outcome_preserved_when_brake_unconfirmed(device):
    robot, controller = device
    save_profile(robot)
    result = completed()
    result.steps[0][0].record.phase = SimpleNamespace(kind="outcome_unknown")
    controller.start_job.return_value = SimpleNamespace(
        id="unknown-run", wait=AsyncMock(return_value=result)
    )
    controller.stop.return_value = SimpleNamespace(completed=False)
    with pytest.raises(ArmError, match="Stop unconfirmed.*unknown-run.*outcome unknown"):
        await robot.pour(AsyncMock())
    controller.start_job.assert_awaited_once()


def lift_state(z=0.10, *, command="previous"):
    state = sample(opening=0.115)
    state.controller = "ik"
    state.last_command = SimpleNamespace(command_id=command)
    state.tool = SimpleNamespace(position=[0.25, 0.0, z], quaternion=[0.0, 0.0, 0.0, 1.0])
    return state


def lifted(z=0.12):
    after = lift_state(z, command="lift-command")
    after.measured_joints = [0.05] * 5
    return after


def preview(candidates, **changes):
    (candidate,) = candidates
    pose = {
        "joints": [0.05] * 5,
        "orientation": {
            "approach": [1.0, 0.0, 0.0],
            "jaw_yaw_radians": 0.0,
        },
        "position": candidate.pose.position,
        "position_error_meters": 0.0,
        "orientation_error_radians": 0.0,
        "quaternion": candidate.pose.orientation.quaternion,
        **changes,
    }
    projection = {
        "calculation_milliseconds": 1.0,
        "jaw_yaw_ranges": [],
        "outcome": {"kind": "projected", "pose": pose, "within_tolerance": True},
        "requested": None,
    }
    return PosePreviewBatchResponse.model_validate(
        {"results": [{"id": candidate.id, "answer": {"status": "projected", "projection": projection}}]}
    )


async def test_lift_without_teaching_uses_validated_joint_solution_once(device):
    robot, controller = device
    controller.state.side_effect = [lift_state() for _ in range(4)] + [lifted(), lifted()]
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(
        id="up", wait=AsyncMock(return_value=completed())
    )
    probe = await robot.probe()
    assert probe["lift_ready"] and not probe["ready"] and probe["xyz_mm"] == [250, 0, 100]
    controller.start_job.assert_not_called()
    progress = AsyncMock()
    result = await robot.lift(progress, guard=lambda: None)
    assert result == {"start_z_mm": 100, "end_z_mm": 120, "rise_mm": 20, "run_id": "up"}
    candidate = controller.preview_poses.await_args.args[0][0]
    assert candidate.pose.position == pytest.approx([0.25, 0, 0.12])
    assert candidate.pose.orientation.quaternion == [0, 0, 0, 1]
    sent = controller.start_job.await_args
    assert sent.kwargs["expected_revision"] == 3
    assert sent.args[0][0].goal.joints == [0.05] * 5
    assert sent.args[0][0].gripper_opening is None
    assert sent.args[0][0].max_joint_speed == arm.LIFT_SPEED
    progress.assert_awaited_once_with("raised")
    with pytest.raises(ArmError, match="Refresh"):
        await robot.lift(progress, guard=lambda: None)
    controller.start_job.assert_awaited_once()


@pytest.mark.parametrize(
    "bad",
    [
        {"position": [0.25, 0.0, 0.08]},
        {"joints": [2.8] * 5},
        {"quaternion": [0.0, 0.5, 0.0, 0.8660254]},
    ],
)
async def test_lift_rejects_unbounded_preview(device, bad):
    robot, controller = device
    controller.state.side_effect = lift_state
    controller.preview_poses = AsyncMock(side_effect=lambda batch: preview(batch, **bad))
    await robot.probe()
    with pytest.raises(ArmError, match="preview"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


async def test_lift_rejects_stale_revision_between_preview_and_dispatch(device):
    robot, controller = device
    changed = lift_state()
    changed.revision += 1
    controller.state.side_effect = [lift_state(), lift_state(), changed]
    controller.preview_poses = AsyncMock(side_effect=preview)
    await robot.probe()
    with pytest.raises(ArmError, match="changed"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.start_job.assert_not_called()


async def test_lift_fails_when_reported_success_has_no_measured_rise(device):
    robot, controller = device
    controller.state.side_effect = lambda: lift_state(command="lift-command")
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(
        id="up", wait=AsyncMock(return_value=completed())
    )
    await robot.probe()
    progress = AsyncMock()
    with pytest.raises(ArmError, match="Cannot confirm.*Start Z 100.*End Z 100.*run up"):
        await robot.lift(progress, guard=lambda: None)
    controller.start_job.assert_awaited_once()
    controller.stop.assert_awaited_once()
    progress.assert_not_called()


async def test_stop_while_previewing_cancels_lift_before_any_command(device):
    robot, controller = device
    controller.state.side_effect = lift_state

    async def interrupted(candidates):
        await robot.stop()
        return preview(candidates)

    controller.preview_poses = AsyncMock(side_effect=interrupted)
    await robot.probe()
    with pytest.raises(ArmError, match="Interrupted"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


async def test_lift_rejects_refused_preview_without_submission(device):
    robot, controller = device
    controller.state.side_effect = lift_state

    def refuse(candidates):
        answer = {"status": "refused", "reason": "unreachable", "detail": "unreachable"}
        return PosePreviewBatchResponse.model_validate(
            {"results": [{"id": candidates[0].id, "answer": answer}]}
        )

    controller.preview_poses = AsyncMock(side_effect=refuse)
    await robot.probe()
    with pytest.raises(ArmError, match="unreachable"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.start_job.assert_not_called()


async def test_lift_brakes_if_jaws_shift(device):
    robot, controller = device
    changed = lift_state()
    changed.gripper_opening = 0.6
    controller.state.side_effect = [
        lift_state(),
        lift_state(),
        lift_state(),
        lift_state(),
        changed,
        sample(),
        sample(),
    ]
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(id="active", wait=asyncio.Event().wait)
    await robot.probe()
    with pytest.raises(ArmError, match="Jaw opening"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.start_job.assert_awaited_once()
    controller.stop.assert_awaited_once()


async def test_lift_ignores_cached_hold_and_stale_preflight_then_reports_measured_rise(device):
    robot, controller = device
    checked = lift_state()
    start = lift_state()
    joining = lift_state()
    prior = lifted()
    before = lift_state(0.101)
    after = lifted(0.1195)
    controller.state.side_effect = [
        checked,
        checked,
        start,
        gap(),
        start,
        joining,
        joining,
        before,
        prior,  # command id matches but timestamp predates submission
        lift_state(),  # a newer sample still carries the previous command
        after,
        after,
        lifted(0.1195),
    ]
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(
        id="up", wait=AsyncMock(return_value=completed())
    )
    await robot.probe()
    result = await robot.lift(AsyncMock(), guard=lambda: None)
    assert result == {"start_z_mm": 101, "end_z_mm": 119.5, "rise_mm": 18.5, "run_id": "up"}
    controller.start_job.assert_awaited_once()
    controller.stop.assert_not_called()
    assert controller.state.await_count == 13


async def test_lift_never_dispatches_on_duplicate_session_samples(device, monkeypatch):
    robot, controller = device
    monkeypatch.setattr(arm, "RECOVERY_SECONDS", 0.12)
    frames = [lift_state(), lift_state(), lift_state()]
    controller.state.side_effect = lambda: frames.pop(0) if len(frames) > 1 else frames[0]
    controller.preview_poses = AsyncMock(side_effect=preview)
    await robot.probe()
    with pytest.raises(ArmError, match="Stale feedback persisted.*Start Z"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.start_job.assert_not_called()
    controller.stop.assert_not_called()


async def test_lift_requires_post_completion_command_identity(device, monkeypatch):
    robot, controller = device
    monkeypatch.setattr(arm, "RECOVERY_SECONDS", 0.15)
    controller.state.side_effect = lambda: lift_state(0.120 if controller.start_job.called else 0.100)
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(
        id="up", wait=AsyncMock(return_value=completed())
    )
    await robot.probe()
    progress = AsyncMock()
    with pytest.raises(ArmError, match="No fresh hold.*Start Z.*run up") as err:
        await robot.lift(progress, guard=lambda: None)
    assert "End Z" not in str(err.value)
    controller.start_job.assert_awaited_once()
    controller.stop.assert_awaited_once()
    progress.assert_not_called()


async def test_brake_precedes_late_admission_and_specific_cancellation(device):
    robot, controller = device
    braked = asyncio.Event()
    run = SimpleNamespace(id="pending", wait=AsyncMock(), cancel=AsyncMock())

    async def admission(*args, **kwargs):
        await asyncio.wait_for(braked.wait(), 1)
        return run

    async def brake():
        braked.set()
        return SimpleNamespace(completed=True)

    controller.start_job.side_effect = admission
    controller.stop.side_effect = brake
    controller.state.side_effect = lambda: (
        gap() if controller.start_job.called and not braked.is_set() else lift_state()
    )
    controller.preview_poses = AsyncMock(side_effect=preview)
    await robot.probe()
    with pytest.raises(arm._StaleFeedback, match="Stale arm feedback.*Start Z"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.stop.assert_awaited_once()
    controller.start_job.assert_awaited_once()
    run.cancel.assert_awaited_once()
    run.wait.assert_not_called()


async def test_lift_brakes_and_cancels_specific_running_job_on_monitoring_fault(device):
    robot, controller = device
    braked = asyncio.Event()
    running = asyncio.Event()
    cleaned = asyncio.Event()

    async def wait():
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            # Even cleanup of the local HTTP waiter must not delay the brake.
            await asyncio.wait_for(braked.wait(), 1)
            cleaned.set()

    async def brake():
        braked.set()
        return SimpleNamespace(completed=True)

    async def cancel():
        await asyncio.wait_for(braked.wait(), 1)

    run = SimpleNamespace(id="active", wait=wait, cancel=AsyncMock(side_effect=cancel))
    controller.start_job.return_value = run
    controller.stop.side_effect = brake
    controller.state.side_effect = lambda: (
        gap() if running.is_set() and not braked.is_set() else lift_state()
    )
    controller.preview_poses = AsyncMock(side_effect=preview)
    await robot.probe()
    with pytest.raises(arm._StaleFeedback, match="Stale arm feedback"):
        await robot.lift(AsyncMock(), guard=lambda: None)
    controller.stop.assert_awaited_once()
    controller.start_job.assert_awaited_once()
    run.cancel.assert_awaited_once()
    assert cleaned.is_set()


async def test_robot_job_waits_for_matching_hold_without_resending():
    from labagent.robot import RuaRobot

    robot = RuaRobot()
    before = lift_state()
    cached = lift_state()
    cached.mode = "moving"
    cached.active_command = SimpleNamespace(command_id="lift-command")
    robot.handle = SimpleNamespace(state=AsyncMock(side_effect=[cached, lifted(), lifted()]))
    run = completed()
    run.id = "job"
    result = SimpleNamespace(halt=False, is_error=False, interrupted=False, refusal=None, job_run=run)
    robot.tools = SimpleNamespace(execute_one=AsyncMock(return_value=result))
    after = await robot._run({"gripper_opening": 0.115}, "test", before, lambda _: None)
    assert after.last_command.command_id == "lift-command"
    assert robot.handle.state.await_count == 3
    robot.tools.execute_one.assert_awaited_once()
