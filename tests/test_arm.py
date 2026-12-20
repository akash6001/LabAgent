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


def lift_state(z=0.10):
    state = sample(opening=0.115)
    state.controller = "ik"
    state.tool = SimpleNamespace(position=[0.25, 0.0, z], quaternion=[0.0, 0.0, 0.0, 1.0])
    return state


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
    after = lift_state(0.120)
    after.measured_joints = [0.05] * 5
    controller.state.side_effect = [lift_state(), lift_state(), lift_state(), after]
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(
        id="up", wait=AsyncMock(return_value=completed())
    )
    probe = await robot.probe()
    assert probe["lift_ready"] and not probe["ready"] and probe["xyz_mm"] == [250, 0, 100]
    controller.start_job.assert_not_called()
    progress = AsyncMock()
    await robot.lift(progress, guard=lambda: None)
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
    controller.state.side_effect = lift_state
    controller.preview_poses = AsyncMock(side_effect=preview)
    controller.start_job.return_value = SimpleNamespace(
        id="up", wait=AsyncMock(return_value=completed())
    )
    await robot.probe()
    progress = AsyncMock()
    with pytest.raises(ArmError, match="Cannot confirm"):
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
