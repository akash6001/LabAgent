"""Supervised SO-101 actions. No pose comes from a model or browser."""

import asyncio
import itertools
import json
import math
import os
import re
import shutil
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ArmError(RuntimeError):
    """A refusal or uncertain outcome. Never automatically retry a pour."""


class _StaleFeedback(ArmError):
    """Eligible for a bounded read-only check only at a stationary boundary."""


class _ExpiredSample(_StaleFeedback):
    """A timestamped cached reading is too old. No controller fault was reported."""


POSES = ("home", "approach", "grasp", "lift", "above", "tilt")
DEFAULT_PATH = Path(".labagent/arm.json")
TOLERANCE = 0.065  # rad, a tracking guard, not a claim about tool accuracy
WRIST_ROLL = 4
RIGHT_TILT = (
    "Teach a distinct clockwise roll from Above to Tilt, looking from the wrist toward the fingertips."
)
RECOVERY_SECONDS = 2.5
LIFT_METRES = 0.020
LIFT_SPEED = 0.15
_MS = 1_000_000
_MAX_LEAD = 400 * _MS
_LEAD_SPREAD = 60 * _MS


def _clock_offsets(clock):
    """Select exactly one correction, even during an NTP source change."""
    if os.getenv("LABAGENT_WSL_CHRONY") == "1":
        from .timebase import correction_ns

        return correction_ns(), 0
    return 0, clock.offset_ns if clock else 0


class _FeedbackClock:
    """Estimate only a server clock lead, from independent stationary observations."""

    def __init__(self):
        self.offset_ns = 0
        self.latest = None
        self._window = deque(maxlen=9)
        self._reference = None

    def observe(self, state):
        # Use just one clock source. An NTP correction is independent of robot data.
        if os.getenv("LABAGENT_WSL_CHRONY") == "1":
            return
        stamp = state.sampled_unix_nano
        if (
            not stamp
            or state.mode not in {"holding", "disabled"}
            or state.active_command
            or state.fault
            or state.active_trip
            or state.interlocks
            or state.recovery_issue
            or len(state.measured_joints) != 5
            or not all(map(math.isfinite, state.measured_joints))
            or state.gripper_opening is None
            or not math.isfinite(state.gripper_opening)
        ):
            self._window.clear()
            return
        now = time.time_ns()
        sampled = int(stamp.root)
        lead = sampled - now
        if not 0 < lead <= _MAX_LEAD:
            return
        if self._window:
            previous, last, _ = self._window[-1]
            if sampled <= last or now <= previous:
                return
            ref = self._reference
            if (
                now - previous > 750 * _MS
                or state.revision != ref.revision
                or state.mode != ref.mode
                or _distance(state.measured_joints, ref.measured_joints) > 0.015
                or abs(state.gripper_opening - ref.gripper_opening) > 0.015
            ):
                self._window.clear()
        if not self._window:
            self._reference = state
        self._window.append((now, sampled, lead))
        if len(self._window) < 5 or now - self._window[0][0] < 250 * _MS:
            return
        # Network delay lowers the observed lead. Require a cluster of five and
        # discard its highest value so one future outlier cannot set the clock.
        leads = sorted(entry[2] for entry in self._window)
        for i in range(4, len(leads)):
            if leads[i] - leads[i - 4] <= _LEAD_SPREAD:
                self.offset_ns = max(self.offset_ns, leads[i - 1])


_monitors = {}
_current_clock = ContextVar("rua_feedback_clock", default=None)


@contextmanager
def _clock_scope(identity, *, monitor=False):
    """Share calibration only with SDK connections to this exact assignment."""
    key = tuple(sorted(identity.items()))
    clock = _FeedbackClock() if monitor else _monitors.get(key)
    if monitor:
        _monitors[key] = clock
    token = _current_clock.set(clock)
    try:
        yield clock
    finally:
        _current_clock.reset(token)
        if monitor:
            clock.latest = None
        if monitor and _monitors.get(key) is clock:
            del _monitors[key]


async def _check_wrist_joint(client):
    async with asyncio.timeout(3):
        names = (await client.state()).joint_names
    if len(names) != 5 or names.count("wrist_roll") != 1 or names[WRIST_ROLL] != "wrist_roll":
        raise ArmError("Cannot verify SO-101 wrist_roll as joint five. Check the assigned arm.")


def _right_tilt(above, tilt):
    # Both SO-101 URDFs put wrist_roll on gripper_link +Z. The fixed tool
    # transform rotates by pi about Y, so the tips point down the opposite
    # axis. Looking toward the tips, decreasing wrist_roll is clockwise.
    # Keep the two accepted endpoint intervals disjoint, even at their limits.
    return above[WRIST_ROLL] - TOLERANCE > tilt[WRIST_ROLL] + TOLERANCE


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    server: str
    robot: str
    arm: str
    arm_id: str
    poses: dict[str, list[float]]
    opened: float
    close: float
    held_min: float
    held_max: float
    speed: float = Field(default=0.2, gt=0, le=0.35)
    dwell: float = Field(default=0.5, ge=0, le=2)

    @model_validator(mode="after")
    def validate_path(self):
        if set(self.poses) != set(POSES):
            raise ValueError("Teach all six poses")
        for pose in self.poses.values():
            if len(pose) != 5 or any(abs(q) > math.pi for q in pose):
                raise ValueError("Expected five SO-101 joint angles in radians")
        if not _right_tilt(self.poses["above"], self.poses["tilt"]):
            raise ValueError(RIGHT_TILT)
        for a, b in itertools.pairwise(POSES):
            delta = _distance(self.poses[a], self.poses[b])
            if not 0.01 <= delta <= math.pi:
                raise ValueError(f"Check the motion from {a} to {b}")
        if not (0 <= self.close < self.held_min < self.held_max < self.opened - 0.05 <= 0.95):
            raise ValueError("Check the empty, holding and open gripper ranges")
        return self


def _distance(a, b):
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def _read_profile(path):
    try:
        return Profile.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        if isinstance(exc, ValidationError) and RIGHT_TILT in str(exc):
            raise ArmError(f"Invalid taught profile. {RIGHT_TILT}") from exc
        raise ArmError("Missing or invalid taught profile. Run python -m labagent.teach.") from exc


async def _token(server):
    if token := os.getenv("RUA_API_TOKEN"):
        return token
    cli = shutil.which("rua") or str(Path(sys.executable).with_name("rua"))
    proc = await asyncio.create_subprocess_exec(
        cli,
        "auth",
        "token",
        "--api-url",
        server,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(6):
            data, _ = await proc.communicate()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    token = json.loads(data).get("access_token") if proc.returncode == 0 else None
    if not token:
        raise ArmError("RUA login unavailable. Check rua auth status.")
    return token


@asynccontextmanager
async def connection():
    """Resolve a stable Cloud assignment, never the first robot by default."""
    try:
        from hebbian_rua import RuaClient

        server = os.getenv("RUA_API_URL", "").rstrip("/")
        robot = os.getenv("RUA_ROBOT", "")
        url = urlsplit(server)
        if not robot or url.scheme != "https" or not url.hostname or url.username:
            raise ArmError("Set RUA_API_URL to the HTTPS API origin and RUA_ROBOT to the assigned ID.")
        async with RuaClient(server=server, robot=robot, bearer_token=await _token(server)) as client:
            async with asyncio.timeout(10):
                # Inventory and the selected robot's state stream are independent reads.
                async with asyncio.TaskGroup() as reads:
                    inventory = reads.create_task(client.list_robots())
                    role = reads.create_task(client.resolve_arm_name(os.getenv("RUA_ARM") or None))
                entry = next((item for item in inventory.result() if item.id == robot), None)
                if entry is None:
                    raise ArmError("Assigned RUA robot ID not found. Check rua arms robots.")
                name = role.result()
                arm = client.arm(name)
                # Cloud names identify physical hardware. State and jobs address the role.
                device = next((a for a in entry.arms if a.role == name), None)
                if not device:
                    raise ArmError("RUA assignment no longer includes this arm.")
                identity = {"server": server, "robot": robot, "arm": name, "arm_id": device.id}
                if not device.feedback_fresh:
                    with _clock_scope(identity):
                        await _stationary(arm, after_gap=True)
                    listing = next((r for r in await client.list_robots() if r.id == robot), None)
                    if not listing or not any(
                        a.role == name and a.id == device.id and a.feedback_fresh for a in listing.arms
                    ):
                        raise ArmError("RUA still reports stale feedback or a changed assignment.")
                    entry = listing
            with _clock_scope(identity):
                yield client, arm, identity, entry.can_control
    except ArmError:
        raise
    except Exception as exc:
        # Do not forward SDK errors containing request details or credentials.
        raise ArmError("RUA communication failed. Check auth, arm selection and live feedback.") from exc


def check_state(state, *, clock=None):
    if state.interlocks or state.active_trip or state.recovery_issue:
        raise ArmError("Arm blocked by a fault or interlock. Inspect it in RUA.")
    if state.fault:
        # RUA server-core/runtime/state.rs projects a specific synthetic fault
        # for a telemetry gap. Never interpret another fault as transient.
        if state.mode == "faulted" and re.fullmatch(
            r"No feedback for [0-9]+\.[0-9] s; the arm's state is not live", state.fault
        ):
            raise _StaleFeedback("Stale arm feedback from RUA. Inspect the controller connection.")
        if state.fault == "No feedback from the arm yet":
            raise _StaleFeedback(
                "RUA controller offline. Check the physical connection with the organizer."
            )
        raise ArmError("Arm reports a fault. Inspect it in RUA.")
    stamp = state.sampled_unix_nano
    clock = clock or _current_clock.get()
    ntp, offset = _clock_offsets(clock)
    lead = int(stamp.root) - (time.time_ns() + ntp) if stamp else 0
    if not stamp:
        raise _StaleFeedback("Stale arm feedback. RUA supplied no sample timestamp.")
    # The absolute cap bounds the *learned offset*. Apply the same jitter
    # tolerance at its upper edge as everywhere else on a calibrated stream.
    # With no matching calibration the original 250 ms bound still applies.
    if lead > 250 * _MS and (offset > _MAX_LEAD or lead - offset > _LEAD_SPREAD):
        raise _StaleFeedback("Arm feedback timestamp is in the future. Check the system clock.")
    if len(state.measured_joints) != 5 or not all(map(math.isfinite, state.measured_joints)):
        raise ArmError("Expected five live SO-101 joint measurements.")
    if state.gripper_opening is None or not math.isfinite(state.gripper_opening):
        raise ArmError("Gripper feedback missing.")
    if offset - lead > 750 * _MS:
        age = (offset - lead) / _MS
        raise _ExpiredSample(f"Stale arm feedback. Latest checked sample was {age:.0f} ms old.")


def _held(state, profile):
    if not profile.held_min <= state.gripper_opening <= profile.held_max:
        raise ArmError("Grip outside the taught range. Check the tube before recovery.")


def _tilt_monitor(before, profile):
    lowest = before.measured_joints[WRIST_ROLL]
    target = profile.poses["tilt"][WRIST_ROLL]

    def monitor(state):
        nonlocal lowest
        _held(state, profile)
        roll = state.measured_joints[WRIST_ROLL]
        if not target - TOLERANCE <= roll <= lowest + TOLERANCE:
            raise ArmError("Wrist reversed or exceeded the taught clockwise tilt. Inspect the tube.")
        lowest = min(lowest, roll)

    return monitor


def _check_pose(state, profile, pose, carrying):
    check_state(state)
    if state.mode != "holding" or state.active_command:
        raise ArmError("Arm must be enabled and holding still under operator supervision.")
    if _distance(state.measured_joints, profile.poses[pose]) > TOLERANCE:
        raise ArmError(f"Arm outside the taught {pose} pose.")
    if carrying:
        _held(state, profile)
    elif abs(state.gripper_opening - profile.opened) > 0.05:
        raise ArmError("Gripper is not at its taught open position.")


def _matches(profile, identity):
    return all(getattr(profile, key) == value for key, value in identity.items())


async def _stationary(
    arm,
    *,
    revision=None,
    verify=None,
    guard=None,
    after_gap=False,
    previous=None,
    tilted=False,
    newer_than=None,
    completed_id=None,
):
    """Recover only a read between jobs. Never used to wait out an active motion fault."""
    first = None
    try:
        async with asyncio.timeout(1 if tilted else RECOVERY_SECONDS):
            while True:
                if guard:
                    guard()
                state = await arm.state()
                if revision is None:
                    revision = state.revision
                if revision != state.revision:
                    raise ArmError("Arm revision changed. Recheck the workspace.")
                try:
                    check_state(state)
                except _StaleFeedback:
                    if (
                        tilted
                        or state.mode not in {"holding", "disabled", "faulted"}
                        or state.active_command
                    ):
                        raise
                    after_gap = True
                    first = None
                else:
                    if newer_than is not None and int(state.sampled_unix_nano.root) <= newer_than:
                        await asyncio.sleep(0.03)
                        continue
                    if completed_id is not None:
                        # Job results and state arrive over separate transports. The controller's
                        # completion clock need not match the server's sample receipt clock.
                        if state.active_command and state.active_command.command_id != completed_id:
                            raise ArmError("Another command is active after the completed job.")
                        if (
                            state.mode == "moving"
                            or state.active_command
                            or getattr(state.last_command, "command_id", None) != completed_id
                        ):
                            first = None
                            await asyncio.sleep(0.03)
                            continue
                    # The SDK's 10 Hz cache may still contain the pre-completion frame.
                    if (
                        previous is not None
                        and not after_gap
                        and (
                            state.mode == "moving"
                            or state.active_command
                            or state.sampled_unix_nano == previous.sampled_unix_nano
                        )
                    ):
                        await asyncio.sleep(0.03)
                        continue
                    if verify:
                        verify(state)
                    if not after_gap:
                        return state
                    if state.mode not in {"holding", "disabled"} or state.active_command:
                        raise ArmError("Arm did not remain stationary during the feedback gap.")
                    if first is None:
                        first = state
                    elif int(state.sampled_unix_nano.root) > int(first.sampled_unix_nano.root):
                        if (
                            first.mode != state.mode
                            or _distance(first.measured_joints, state.measured_joints) > 0.015
                            or abs(first.gripper_opening - state.gripper_opening) > 0.015
                        ):
                            raise ArmError("Pose or grip changed after feedback loss. Inspect the arm.")
                        return state
                await asyncio.sleep(0.05)
    except TimeoutError as exc:
        if completed_id is not None:
            raise ArmError("No fresh hold confirmed after the completed job. Inspect the arm.") from exc
        raise ArmError("Stale feedback persisted. Check the arm and RUA controller connection.") from exc


def _check_result(result, label, run_id):
    from hebbian_rua.client.contract.server_api import JobRunCompleted

    prefix = f"RUA stopped at {label}. Inspect run {run_id}."
    failure = getattr(result.phase, "failure", None)
    stage = getattr(failure, "stage", None)
    if stage == "admission_unknown":
        raise ArmError(f"{prefix} Admission unknown. The arm may have moved. Check it before recovery.")
    steps = getattr(result, "steps", ())
    for step in steps:
        for action in step:
            record = action.record
            if record.phase.kind == "outcome_unknown":
                raise ArmError(f"{prefix} Motion outcome unknown. Inspect the arm before recovery.")
            if getattr(record.command, "pose_limited", None) is not None:
                raise ArmError(f"{prefix} RUA limited the pose. Check reach and reteach the target.")
            if getattr(record.command, "path_limited", None) is not None:
                raise ArmError(f"{prefix} RUA limited the path. Check clearance and reteach the route.")
            completion = getattr(record.phase, "completion", None)
            if not completion or completion.outcome != "completed":
                outcome = getattr(completion, "outcome", record.phase.kind)
                raise ArmError(f"{prefix} Command outcome: {outcome}. Check the arm before recovery.")
    if not isinstance(result.phase, JobRunCompleted):
        detail = getattr(failure, "detail", "")[:180]
        reason = stage or getattr(result.phase, "state", "unknown")
        raise ArmError(f"{prefix} Failure at {reason}. {detail}".rstrip())
    if len(steps) != 1 or not steps[0]:
        raise ArmError(f"{prefix} Missing the expected single-step record. Check the arm.")


async def _feedback(arm, *, monitoring=False):
    # A blocked stream must not leave us waiting through an entire job timeout.
    try:
        async with asyncio.timeout(1):
            state = await arm.state()
    except TimeoutError as exc:
        raise ArmError("No current feedback. Inspect the arm at the bench.") from exc
    try:
        check_state(state)
    except _ExpiredSample:
        # Only for an already submitted job. Never use this for admission, a
        # controller fault, a missing timestamp, or after a change of assignment.
        clock = _current_clock.get()
        if not monitoring or not clock:
            raise
        # Let an already runnable telemetry callback publish its sample.
        # No timed wait, cached-age extension or second command submission.
        if clock.latest is None:
            await asyncio.sleep(0)
        else:
            try:
                check_state(clock.latest)
            except _ExpiredSample:
                await asyncio.sleep(0)
        newer = clock.latest
        if (
            newer is None
            or state.mode not in {"holding", "moving"}
            or state.arm != newer.arm
            or state.revision != newer.revision
            or state.controller != newer.controller
            or not newer.sampled_unix_nano
            or int(newer.sampled_unix_nano.root) <= int(state.sampled_unix_nano.root)
        ):
            raise
        check_state(newer)
        state = newer
    if state.mode not in {"holding", "moving"}:
        raise ArmError("Arm no longer enabled. Inspect the arm at the bench.")
    return state


def _tool_pose(tool):
    if tool is None or len(tool.position) != 3 or not all(map(math.isfinite, tool.position)):
        raise ArmError("RUA could not locate the tool.")
    if len(tool.quaternion) != 4 or not math.isclose(math.hypot(*tool.quaternion), 1, abs_tol=1e-5):
        raise ArmError("Invalid tool orientation.")


def _lift_start(state):
    check_state(state)
    if state.mode != "holding" or state.active_command:
        raise ArmError("Enable and hold the empty arm stationary in RUA before lifting.")
    if getattr(state, "controller", None) != "ik":
        raise ArmError("The 20 mm lift requires the RUA inverse kinematics controller.")
    _tool_pose(state.tool)
    # The supervisor verifies that the gripper is empty. Jaw angle cannot prove it.


def _unchanged(start, state):
    _lift_start(state)
    if (
        state.revision != start.revision
        or _distance(state.measured_joints, start.measured_joints) > 0.015
        or abs(start.gripper_opening - state.gripper_opening) > 0.015
        or math.dist(state.tool.position, start.tool.position) > 0.002
        or not _aligned(state.tool, start.tool.quaternion, 0.025)
    ):
        raise ArmError(
            "The arm changed since the lift check. Inspect it before requesting another move."
        )


def _aligned(tool, quaternion, radians):
    _tool_pose(tool)
    # Quaternions q and -q describe the same rotation.
    dot = abs(math.sumprod(tool.quaternion, quaternion))
    return dot >= math.cos(radians / 2)


async def _preview_lift(arm, state):
    from hebbian_rua.client.contract.server_api import (
        JobJointsGoal,
        JobMove,
        PosePreviewCandidate,
        PreviewPose,
        PreviewRefused,
        ProjectedPoseOutcome,
        QuaternionOrientation,
    )

    x, y, z = state.tool.position
    target = [x, y, z + LIFT_METRES]
    orientation = QuaternionOrientation(quaternion=state.tool.quaternion)
    candidate = PosePreviewCandidate(
        id=str(uuid4()),
        pose=PreviewPose(position=target, orientation=orientation, max_joint_speed=LIFT_SPEED),
    )
    async with asyncio.timeout(4):
        batch = await arm.preview_poses([candidate])
    if len(batch.results) != 1 or batch.results[0].id != candidate.id:
        raise ArmError("RUA preview did not match the requested lift.")
    answer = batch.results[0].answer
    if isinstance(answer, PreviewRefused):
        raise ArmError(f"RUA refused the 20 mm lift preview ({answer.reason}).")
    outcome = answer.projection.outcome
    if not isinstance(outcome, ProjectedPoseOutcome) or not outcome.within_tolerance or outcome.reason:
        raise ArmError("RUA could not reach the 20 mm lift with the same orientation. No move sent.")
    pose = outcome.pose
    if (
        not _aligned(pose, state.tool.quaternion, 0.025)
        or math.dist(pose.position, target) > 0.002
        or len(pose.joints) != 5
        or not all(map(math.isfinite, pose.joints))
        or _distance(state.measured_joints, pose.joints) > 0.35
    ):
        raise ArmError("Lift preview exceeds position, rotation or joint travel limits. No move sent.")
    # Submit only the verified joint solution so a second IK solve cannot change branches.
    return JobMove(goal=JobJointsGoal(joints=pose.joints), max_joint_speed=LIFT_SPEED)


def _lift_envelope(state, start):
    if abs(state.gripper_opening - start.gripper_opening) > 0.03:
        raise ArmError("Jaw opening changed during the lift. Check the gripper.")
    if not _aligned(state.tool, start.tool.quaternion, 0.08):
        raise ArmError("Tool orientation changed during the lift.")
    z = state.tool.position[2] - start.tool.position[2]
    if (
        math.dist(state.tool.position[:2], start.tool.position[:2]) > 0.008
        or not -0.002 <= z <= LIFT_METRES + 0.005
        or _distance(state.measured_joints, start.measured_joints) > 0.40
    ):
        raise ArmError("Arm moved outside the vertical lift envelope. Inspect the bench.")


class Arm:
    def __init__(self, path: str | Path = DEFAULT_PATH):
        self.path = Path(path)
        self._busy = False
        self._active = None
        self._submission = None
        self._waiter = None
        self._interrupted = asyncio.Event()
        self._lift_check = None

    async def probe(self) -> dict:
        """Read-only. Does not connect a control session, enable or move the arm."""
        self._lift_check = None
        async with connection() as (client, arm, identity, control):
            state = await _stationary(arm)
            result = {
                "robot": identity["robot"],
                "arm": identity["arm"],
                "mode": str(state.mode),
                "joint_count": len(state.measured_joints),
                "opening": state.gripper_opening,
                "profile": False,
                "ready": False,
                "lift_ready": False,
                "xyz_mm": None,
            }
            tool = getattr(state, "tool", None)
            if tool and all(map(math.isfinite, tool.position)):
                result["xyz_mm"] = [round(x * 1000, 1) for x in tool.position]
            try:
                if self._busy or not control:
                    raise ArmError("The arm is busy or the account lacks control permission.")
                _lift_start(state)
                result["lift_ready"] = True
                self._lift_check = (identity, state)
            except ArmError as exc:
                result["lift_reason"] = str(exc)
            try:
                profile = _read_profile(self.path)
                result["profile"] = _matches(profile, identity)
                if not result["profile"] or not control:
                    raise ArmError("Check profile identity and RUA control permission.")
                await _check_wrist_joint(client)
                _check_pose(state, profile, "home", False)
                result["ready"] = not self._busy
            except ArmError as exc:
                result["reason"] = str(exc)
            return result

    def _check_stop(self, guard):
        if self._interrupted.is_set():
            raise ArmError("Interrupted. Inspect the arm before any further command.")
        if guard is not None:
            guard()

    async def stop(self) -> None:
        """Latch the current operation and request a brake. Never issue disable/home."""
        self._interrupted.set()
        self._lift_check = None
        arm = self._active
        if arm is not None:
            try:
                async with asyncio.timeout(3):
                    if not (await arm.stop()).completed:
                        raise ArmError("Brake refused")
                    # Require fresh hold feedback after the stop acknowledgement.
                    first = await arm.state()
                    while True:
                        await asyncio.sleep(0.03)
                        state = await arm.state()
                        check_state(state)
                        if not first.sampled_unix_nano:
                            first = state
                            continue
                        if (
                            state.mode == "holding"
                            and not state.active_command
                            and int(state.sampled_unix_nano.root) > int(first.sampled_unix_nano.root)
                        ):
                            break
            except Exception as exc:
                raise ArmError("Stop unconfirmed. Use the physical cutoff and inspect the arm.") from exc

    @asynccontextmanager
    async def _operating(self, arm):
        self._active = arm
        try:
            yield
        except BaseException as original:
            # Brake immediately. A late admission may still need its own cancellation.
            brake, cancel = await asyncio.shield(
                asyncio.gather(self.stop(), self._cancel_submission(), return_exceptions=True)
            )
            if isinstance(brake, ArmError):
                if isinstance(original, ArmError):
                    raise type(original)(f"{brake} {original}") from original
                raise brake
            if isinstance(cancel, BaseException) and isinstance(original, ArmError):
                raise type(original)(
                    f"{original} Job cancellation unconfirmed. Check RUA history."
                ) from original
            raise
        finally:
            self._active = None
            self._submission = None
            self._waiter = None

    async def _cancel_submission(self):
        async with asyncio.timeout(3):
            if self._waiter:
                self._waiter.cancel()
            try:
                if self._submission is not None:
                    run = await self._submission
                    cancel = getattr(run, "cancel", None)
                    if callable(cancel):
                        await cancel()
            finally:
                if self._waiter:
                    await asyncio.gather(self._waiter, return_exceptions=True)

    async def lift(
        self, progress: Callable[[str], Awaitable[None]], *, guard: Callable[[], None]
    ) -> dict:
        """One supervised +20 mm tool target. The operator must confirm an empty jaw."""
        if self._busy or not self._lift_check:
            raise ArmError("Refresh the RUA lift check and confirm an empty gripper before lifting.")
        binding, checked = self._lift_check
        self._lift_check = None
        self._busy = True
        self._interrupted.clear()
        start = final = run_id = None

        def check():
            self._check_stop(guard)

        async def preflight(arm, reference, *, joined=False):
            return await _stationary(
                arm,
                revision=reference.revision,
                verify=lambda state: _unchanged(reference, state),
                guard=check,
                newer_than=int(reference.sampled_unix_nano.root),
                after_gap=joined,
            )

        try:
            check()
            async with connection() as (client, arm, identity, control):
                if not control or binding != identity:
                    raise ArmError("RUA hardware or control access changed. No motion sent.")
                start = await preflight(arm, checked)
                check()
                move = await _preview_lift(arm, start)
                check()
                async with asyncio.timeout(20), client.session(client="LabAgent", record=True):
                    start = await preflight(arm, start, joined=True)
                    check()
                    async with self._operating(arm):
                        run_id, result = await self._step(
                            arm, move, "lift 20 mm", start, guard, lambda s: _lift_envelope(s, start)
                        )
                        actions = result.steps[0]
                        if len(actions) != 1 or not getattr(actions[0].record, "command_id", None):
                            raise ArmError("Missing a unique RUA command identifier for the lift.")
                        final = await _stationary(
                            arm,
                            revision=start.revision,
                            newer_than=int(start.sampled_unix_nano.root),
                            completed_id=actions[0].record.command_id,
                            after_gap=True,
                            guard=check,
                            verify=_lift_start,
                        )
                        _lift_envelope(final, start)
                        x, y, z = start.tool.position
                        if (
                            math.dist(final.tool.position, [x, y, z + LIFT_METRES]) > 0.004
                            or _distance(final.measured_joints, move.goal.joints) > TOLERANCE
                        ):
                            raise ArmError("Cannot confirm the requested 20 mm rise. Check the arm.")
                        check()
                        await progress("raised")
                        return {
                            "start_z_mm": round(z * 1000, 3),
                            "end_z_mm": round(final.tool.position[2] * 1000, 3),
                            "rise_mm": round((final.tool.position[2] - z) * 1000, 3),
                            "run_id": run_id,
                        }
        except ArmError as exc:
            details = []
            if start is not None:
                details.append(f"Start Z {start.tool.position[2] * 1000:.3f} mm.")
            if final is not None:
                details.append(f"End Z {final.tool.position[2] * 1000:.3f} mm.")
            if run_id:
                details.append(f"Inspect RUA run {run_id}.")
            if not details:
                raise
            raise type(exc)(f"{exc} {' '.join(details)}") from exc
        finally:
            self._busy = False

    async def pour(
        self, progress: Callable[[str], Awaitable[None]], *, guard: Callable[[], None] | None = None
    ) -> None:
        from hebbian_rua.client.contract.server_api import JobGripper, JobJointsGoal, JobMove

        if self._busy:
            raise ArmError("An arm operation is already in progress.")
        profile = _read_profile(self.path)
        self._lift_check = None
        self._busy = True
        self._interrupted.clear()
        try:
            self._check_stop(guard)
            async with connection() as (client, arm, identity, control):
                if not control or not _matches(profile, identity):
                    raise ArmError("Check the assigned arm, taught profile and RUA control permission.")
                await _check_wrist_joint(client)
                self._check_stop(guard)
                async with asyncio.timeout(180), client.session(client="LabAgent", record=True):
                    current, carrying = "home", False

                    async def read_pose(revision=None, previous=None):
                        return await _stationary(
                            arm,
                            revision=revision,
                            previous=previous,
                            guard=lambda: self._check_stop(guard),
                            verify=lambda state: _check_pose(state, profile, current, carrying),
                            # A stationary, tilted tube can still pour. Never wait out a gap here.
                            tilted=current == "tilt",
                        )

                    start = await read_pose()
                    self._check_stop(guard)
                    async with self._operating(arm):
                        for target in (
                            "approach",
                            "grasp",
                            "close",
                            "lift",
                            "above",
                            "tilt",
                            "above",
                            "lift",
                            "grasp",
                            "release",
                            "approach",
                            "home",
                        ):
                            self._check_stop(guard)
                            before = await read_pose(start.revision)
                            gripping = target in {"close", "release"}
                            if gripping:
                                opening = profile.close if target == "close" else profile.opened
                                step = JobGripper(gripper_opening=opening, max_joint_speed=profile.speed)
                            else:
                                step = JobMove(
                                    goal=JobJointsGoal(joints=profile.poses[target]),
                                    max_joint_speed=profile.speed,
                                )
                            monitor = (
                                (lambda s: _held(s, profile)) if carrying and not gripping else None
                            )
                            if target == "tilt":
                                monitor = _tilt_monitor(before, profile)
                            await self._step(arm, step, target, before, guard, monitor)
                            if gripping:
                                carrying = target == "close"
                            else:
                                current = target
                            await read_pose(start.revision, before)
                            if target == "tilt":
                                deadline = time.monotonic() + profile.dwell
                                while (remaining := deadline - time.monotonic()) > 0:
                                    await asyncio.sleep(min(remaining, 0.1))
                                    self._check_stop(guard)
                                    await read_pose(start.revision)
                            self._check_stop(guard)
                            await progress(target)
        finally:
            self._busy = False

    async def _step(self, arm, step, label, before, guard, monitor):
        async def submit():
            self._check_stop(guard)
            check_state(before)
            return await arm.start_job(
                [step], expected_revision=before.revision, purpose=f"LabAgent: {label}"
            )

        async def watch(task):
            while True:
                done, _ = await asyncio.wait([task], timeout=0.1)
                self._check_stop(guard)
                if done:
                    return task.result()
                state = await _feedback(arm, monitoring=True)
                if state.revision != before.revision:
                    raise ArmError("Arm revision changed during motion.")
                if monitor:
                    monitor(state)

        self._check_stop(guard)
        run = None
        try:
            async with asyncio.timeout(30):
                self._submission = asyncio.create_task(submit())
                run = await watch(self._submission)
                self._waiter = asyncio.create_task(run.wait())
                result = await watch(self._waiter)
                self._waiter = None
                if getattr(result, "id", run.id) != run.id:
                    raise ArmError(f"Unexpected RUA result for run {run.id}. Inspect the arm.")
                self._submission = None
                _check_result(result, label, run.id)
                return run.id, result
        except ArmError:
            raise
        except Exception as exc:
            stage = f"outcome of run {run.id}" if run else "job admission"
            raise ArmError(f"RUA {stage} unknown at {label}. Inspect the arm and job history.") from exc
