"""The only motions the interface sends: straight tool moves that keep orientation, one wrist roll,
and the gripper. Each move is previewed by RUA first and only its verified joint solution is sent,
so RUA's own reach and joint limits always apply. Built on the checks in arm.py.
"""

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

    async def __aenter__(self):
        self._interrupted.clear()
        self._stack = AsyncExitStack()
        try:
            client, arm, identity, control = await self._stack.enter_async_context(connection())
            if not control:
                raise ArmError("This RUA account cannot control the arm. Check the workspace role.")
            await _check_wrist_joint(client)
            await self._stack.enter_async_context(client.session(client="LabAgent", record=True))
            self.handle, self.identity = arm, identity
            state = await _stationary(arm, after_gap=True)
            self._ready(state)
            return self
        except BaseException:
            await self._stack.aclose()
            raise

    async def __aexit__(self, *exc):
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
        async with self._operating(self.handle):
            _, result = await self._step(self.handle, step, label, before, None, None)
            actions = result.steps[0]
            command = getattr(actions[0].record, "command_id", None) if len(actions) == 1 else None
            if not command:
                raise ArmError(f"Missing a RUA command identifier for {label}.")
            after = await _stationary(
                self.handle,
                revision=before.revision,
                newer_than=int(before.sampled_unix_nano.root),
                completed_id=command,
                after_gap=True,
                guard=self._guard,
            )
            self._ready(after)
            check_after(after)
            return after

    async def move_to(self, xyz, label="move"):
        from hebbian_rua.client.contract.server_api import (
            JobJointsGoal,
            JobMove,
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
        step = JobMove(goal=JobJointsGoal(joints=list(pose.joints)), max_joint_speed=self.speed)

        def arrived(state):
            if math.dist(state.tool.position, target) > 0.005:
                raise ArmError(f"The arm stopped short during {label}. Check the bench.")

        await self._run(step, label, before, arrived)

    async def roll_to(self, radians, label="wrist roll"):
        from hebbian_rua.client.contract.server_api import JobJointsGoal, JobMove

        before = await self._state()
        joints = list(before.measured_joints)
        if abs(radians - joints[WRIST_ROLL]) > math.radians(120):
            raise ArmError("Wrist roll larger than 120°. No move sent.")
        joints[WRIST_ROLL] = float(radians)
        step = JobMove(goal=JobJointsGoal(joints=joints), max_joint_speed=self.speed)

        def arrived(state):
            if abs(state.measured_joints[WRIST_ROLL] - radians) > 0.08:
                raise ArmError(f"The wrist did not reach the {label} angle.")

        await self._run(step, label, before, arrived)

    async def grip(self, opening, label="gripper"):
        from hebbian_rua.client.contract.server_api import JobGripper

        before = await self._state()
        step = JobGripper(gripper_opening=float(opening), max_joint_speed=self.speed)
        await self._run(step, label, before, lambda state: None)
