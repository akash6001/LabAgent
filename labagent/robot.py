"""The only motions the interface sends: straight tool moves that keep orientation, one wrist roll,
and the gripper. They go through Hebbian RUA's agent tools (RobotTools, the same `run_job` tool
RUA's own agent calls) inside one recorded RUA agent task, so RUA history shows each generated
instruction. Each move is previewed by RUA first and only its verified joint solution is sent, so
RUA's own reach and joint limits always apply. Built on the checks in arm.py.
"""

import asyncio
import contextlib
import math
from contextlib import AsyncExitStack
from dataclasses import dataclass
from uuid import uuid4

import numpy as np

from .arm import (
    WRIST_ROLL,
    Arm,
    ArmError,
    _aligned,
    _check_wrist_joint,
    _distance,
    _stationary,
    _tool_pose,
    check_state,
    connection,
)

MAX_JOINT_TRAVEL = 0.6  # rad per generated move, a guard against an unexpected IK branch


def describe(delta_m):
    """A generated move in words, arm frame: x forward, y left, z up."""
    names = (("forward", "back"), ("left", "right"), ("up", "down"))
    parts = [
        f"{abs(v) * 1000:.0f} mm {names[i][0] if v > 0 else names[i][1]}"
        for i, v in enumerate(delta_m)
        if abs(v) >= 0.0005
    ]
    return "Move gripper " + (", ".join(parts) if parts else "0 mm")


@dataclass
class Pose:
    xyz: np.ndarray  # tool position in the arm base frame, metres
    quaternion: list
    joints: list
    opening: float


class RuaRobot(Arm):
    """One RUA control session for a whole calibration or run."""

    def __init__(self):
        super().__init__()
        self._stack = None
        self.handle = None
        self.identity = None
        self.speed = 0.15
        self.tools = None
        self.agent = None
        self.sent = []  # the instructions sent to RUA, newest last

    async def __aenter__(self):
        self._interrupted.clear()
        self._stack = AsyncExitStack()
        try:
            client, arm, identity, control = await self._stack.enter_async_context(connection())
            if not control:
                raise ArmError("This RUA account cannot control the arm. Check the workspace role.")
            await _check_wrist_joint(client)
            await self._stack.enter_async_context(client.session(client="LabAgent", record=True))
            from hebbian_rua import RobotTools
            from hebbian_rua.client.llm.agent_task import agent_task

            self.agent = await self._stack.enter_async_context(
                agent_task(client, "LabAgent phone-guided pour", report_error=lambda e: None)
            )
            self.tools = self.agent.robot_tools(RobotTools(client, identity["arm"]))
            self.handle, self.identity = arm, identity
            state = await _stationary(arm, after_gap=True)
            self._ready(state)
            return self
        except BaseException:
            await self._stack.aclose()
            raise

    async def __aexit__(self, *exc):
        from hebbian_rua.client.contract.server_api import TaskOutcome

        if self.agent is not None and exc[0] is None:
            self.agent.outcome = TaskOutcome.succeeded
        elif self.agent is not None:
            self.agent.outcome, self.agent.detail = TaskOutcome.failed, str(exc[1])[:200]
        self.handle = None
        await self._stack.aclose()

    @staticmethod
    def _ready(state):
        check_state(state)
        if state.mode != "holding" or state.active_command:
            raise ArmError("Enable the arm in the RUA viewer and let it hold still.")
        if getattr(state, "controller", None) != "ik":
            raise ArmError("Tool moves need the RUA inverse kinematics controller.")
        _tool_pose(state.tool)

    async def _state(self):
        state = await _stationary(self.handle, guard=self._guard)
        self._ready(state)
        return state

    def _guard(self):
        self._check_stop(None)

    async def read(self) -> Pose:
        s = await self._state()
        return Pose(
            np.array(s.tool.position, float),
            list(s.tool.quaternion),
            list(s.measured_joints),
            s.gripper_opening,
        )

    async def _run(self, step, label, before, check_after):
        """Send one step through RUA's agent `run_job` tool and wait for a settled, checked arm."""
        from hebbian_rua import RobotToolCall

        self.sent = (self.sent + [label])[-50:]
        call = RobotToolCall(str(uuid4()), "run_job", {"purpose": f"LabAgent: {label}", "steps": [step]})
        async with self._operating(self.handle):
            job = asyncio.create_task(self.tools.execute_one(call, expected_revision=before.revision))
            try:
                while not job.done():
                    await asyncio.wait([job], timeout=0.1)
                    self._check_stop(None)
            except BaseException:
                job.cancel()
                await asyncio.shield(self._cancel_jobs())
                raise
            result = job.result()
            if result.halt or result.is_error or result.interrupted or result.refusal:
                raise ArmError(f"RUA did not complete '{label}': {result.text[:240]}")
            after = await _stationary(
                self.handle,
                revision=before.revision,
                newer_than=int(before.sampled_unix_nano.root),
                after_gap=True,
                guard=self._guard,
            )
            self._ready(after)
            check_after(after)
            return after

    async def _cancel_jobs(self):
        """Also cancel RUA agent-tool jobs; the brake in Arm.stop has already been requested."""
        with contextlib.suppress(Exception):
            async with asyncio.timeout(3):
                await self.tools.cancel_active_jobs()

    async def stop(self):
        await super().stop()
        if self.tools is not None:
            await self._cancel_jobs()

    async def move_to(self, xyz, label="move", speed=None):
        from hebbian_rua.client.contract.server_api import (
            PosePreviewCandidate,
            PreviewPose,
            PreviewRefused,
            ProjectedPoseOutcome,
            QuaternionOrientation,
        )

        before = await self._state()
        target = [float(v) for v in xyz]
        orientation = QuaternionOrientation(quaternion=before.tool.quaternion)
        candidate = PosePreviewCandidate(
            id=str(uuid4()),
            pose=PreviewPose(position=target, orientation=orientation, max_joint_speed=self.speed),
        )
        batch = await self.handle.preview_poses([candidate])
        if len(batch.results) != 1 or batch.results[0].id != candidate.id:
            raise ArmError("RUA preview did not match the requested move.")
        answer = batch.results[0].answer
        if isinstance(answer, PreviewRefused):
            raise ArmError(f"RUA refused the move ({answer.reason}). No move sent.")
        outcome = answer.projection.outcome
        if (
            not isinstance(outcome, ProjectedPoseOutcome)
            or not outcome.within_tolerance
            or outcome.reason
        ):
            raise ArmError(
                "RUA cannot reach that position with the same gripper orientation. No move sent."
            )
        pose = outcome.pose
        if (
            not _aligned(pose, before.tool.quaternion, 0.03)
            or math.dist(pose.position, target) > 0.002
            or len(pose.joints) != 5
            or _distance(before.measured_joints, pose.joints) > MAX_JOINT_TRAVEL
        ):
            raise ArmError("The previewed move turns the wrist or joints too far. No move sent.")
        step = _move_step(pose.joints, speed or self.speed)

        def arrived(state):
            if math.dist(state.tool.position, target) > 0.005:
                raise ArmError(f"The arm stopped short during {label}. Check the bench.")

        delta = np.array(target) - np.array(before.tool.position)
        await self._run(step, f"{describe(delta)} ({label})", before, arrived)

    async def roll_to(self, radians, label="wrist roll"):
        before = await self._state()
        joints = list(before.measured_joints)
        if abs(radians - joints[WRIST_ROLL]) > math.radians(120):
            raise ArmError("Wrist roll larger than 120°. No move sent.")
        turn = math.degrees(radians - joints[WRIST_ROLL])
        joints[WRIST_ROLL] = float(radians)
        step = _move_step(joints, self.speed)

        def arrived(state):
            if abs(state.measured_joints[WRIST_ROLL] - radians) > 0.08:
                raise ArmError(f"The wrist did not reach the {label} angle.")

        side = "right" if turn < 0 else "left"
        await self._run(step, f"Tilt gripper {abs(turn):.0f}° {side} ({label})", before, arrived)

    async def grip(self, opening, label="gripper"):
        before = await self._state()
        step = {
            "gripper_opening": float(opening),
            "max_joint_speed_degrees_per_second": math.degrees(self.speed),
        }
        await self._run(step, f"Set gripper opening {opening:.2f} ({label})", before, lambda s: None)


def _move_step(joints_rad, speed_rad_s):
    """A run_job move step in the tool's units (degrees)."""
    return {
        "goal": {"joints_degrees": [math.degrees(float(j)) for j in joints_rad]},
        "max_joint_speed_degrees_per_second": math.degrees(speed_rad_s),
    }
