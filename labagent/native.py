"""Single-arm RUA tools with single-use motion plans for direct voice operation."""

import asyncio
import copy
import json
import math
import time
from uuid import uuid4

from hebbian_rua import RobotToolCall, RobotTools, all_robot_tool_capabilities
from hebbian_rua.client.llm.tool_catalog import configuration_from_capabilities

from .arm import (
    ArmError,
    _check_result,
    _distance,
    _feedback,
    _stationary,
    _tool_pose,
    _unchanged,
    connection,
)

SPEED = "max_joint_speed_degrees_per_second"
MAX_SPEED = 10.0
MAX_PLAN_SECONDS = 10
MAX_JAW_STEP = 0.10
OPEN_TOLERANCE = 0.02
_OPTIONAL_STEP_DEFAULTS = {
    "at_seconds": None,
    "max_joint_acceleration_degrees_per_second_squared": None,
    "max_joint_jerk_degrees_per_second_cubed": None,
    "waypoints": [],
}


def _tools(client, arm):
    config = configuration_from_capabilities(all_robot_tool_capabilities())
    return RobotTools(client, arm.name, configuration=config)


def _call(name, args):
    return RobotToolCall(str(uuid4()), name, args)


def _json(data):
    try:
        result = json.dumps(data, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ArmError("Expected finite JSON tool arguments.") from exc
    if len(result) > 16384:
        raise ArmError("RUA request too large.")
    return result


def _number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ArmError(f"Expected a number between {low} and {high}.")
    return float(value)


def _vector(values, size, bound):
    if not isinstance(values, list) or len(values) != size:
        raise ArmError(f"Expected a vector of length {size}.")
    return [_number(v, -bound, bound) for v in values]


def _mm(values):
    return [round(v * 1000, 3) for v in values]


def _degrees(values):
    return [round(math.degrees(v), 5) for v in values]


def _facts(state):
    _tool_pose(state.tool)
    return {
        "arm": state.arm,
        "mode": str(state.mode),
        "revision": state.revision,
        "xyz_mm": _mm(state.tool.position),
        "quaternion": list(state.tool.quaternion),
        "opening": state.gripper_opening,
        "joints_degrees": _degrees(state.measured_joints),
        "controller": str(state.controller),
    }


def _at_rest(state):
    if state.mode != "holding" or state.active_command or state.controller != "ik":
        raise ArmError("RUA requires an enabled, stationary arm with inverse kinematics control.")
    _tool_pose(state.tool)


def _jaw_feedback(record):
    """RUA can report a completed command even when its jaw stopped short."""
    completion = getattr(getattr(record, "phase", None), "completion", None)
    feedback = getattr(completion, "gripper", None)
    detail = (getattr(completion, "detail", None) or "").lower()
    if getattr(feedback, "kind", None) == "stopped_short" or (
        "gripper" in detail and "stopped short" in detail
    ):
        raise ArmError("Jaw stopped short. Secure any load and inspect the gripper in RUA.")
    return (
        getattr(completion, "outcome", None) == "completed"
        and getattr(feedback, "kind", None) == "reached"
    )


def _check_jaw(state, target):
    if not -OPEN_TOLERANCE <= state.gripper_opening <= 1 + OPEN_TOLERANCE:
        raise ArmError("Jaw outside its calibrated range. Check the gripper in RUA.")
    if abs(target - state.gripper_opening) > MAX_JAW_STEP + 1e-9:
        raise ArmError("Change the measured jaw opening by at most 0.10 in one request.")


def _check_home(state, home):
    if not 1 - OPEN_TOLERANCE <= state.gripper_opening <= 1 + OPEN_TOLERANCE:
        raise ArmError("Rehome requires a fully open, empty gripper and a clear path.")
    changes = [abs(a - b) for a, b in zip(_degrees(state.measured_joints), home, strict=True)]
    if max(changes) > 15 or sum(changes) > 20:
        raise ArmError("Home exceeds 15° per joint or 20° total travel. Inspect the route in RUA.")


def _success(result):
    if result.refusal:
        raise ArmError(f"RUA refused {result.call.name}: {result.refusal.reason}.")
    if result.motion_outcome_uncertain:
        raise ArmError("RUA outcome uncertain. Inspect the arm and job history before continuing.")
    if result.is_error or result.halt or result.interrupted:
        raise ArmError(f"RUA could not complete {result.call.name}. Check the request and arm status.")


async def _preview(tools, args):
    poses = args.get("poses")
    if set(args) != {"poses"} or not isinstance(poses, list) or not 1 <= len(poses) <= 8:
        raise ArmError("Supply one to eight poses to preview.")
    result = await tools.execute_one(_call("preview_pose", args))
    _success(result)
    responses = result.data["results"]
    if len(responses) != len(poses):
        raise ArmError("Incomplete RUA pose preview.")
    compact = []
    for response in responses:
        answer = response["answer"]
        outcome = answer.get("projection", {}).get("outcome", {})
        if answer.get("status") != "projected" or outcome.get("kind") != "projected":
            compact.append(
                {"within_tolerance": False, "reason": outcome.get("reason") or answer.get("reason")}
            )
            continue
        pose = outcome["pose"]
        compact.append(
            {
                "within_tolerance": outcome["within_tolerance"],
                "reason": outcome.get("reason"),
                "xyz_mm": _mm(_vector(pose["position"], 3, 10)),
                "quaternion": _vector(pose["quaternion"], 4, 1.001),
                "joints_degrees": _degrees(_vector(pose["joints"], 5, math.pi)),
                "error_mm": round(pose["position_error_meters"] * 1000, 3),
            }
        )
    return compact


async def _plan(tools, state, name, args, speed_limit):
    start = _facts(state)
    joints, xyz = start["joints_degrees"], start["xyz_mm"]
    if name == "rehome":
        if args or not state.rest_pose:
            raise ArmError("Rehome requires a saved enable pose and no arguments.")
        home = _degrees(_vector(state.rest_pose, 5, math.pi))
        _check_home(state, home)
        _number(speed_limit, 0.001, 2.5)
        return [
            {
                "joints_degrees": home,
                "max_speed_deg_s": round(math.degrees(speed_limit), 2),
                "gripper": "Fully open. RUA restores the saved opening at home.",
            }
        ]
    if name != "run_job" or set(args) != {"steps", "purpose"}:
        raise ArmError("Expected run_job with steps and purpose.")
    steps, purpose = args["steps"], args["purpose"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 3:
        raise ArmError("Request one to three short, separately settled steps.")
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 240:
        raise ArmError("Supply a short job purpose.")
    plan = []
    travel = 0.0
    for step in steps:
        if not isinstance(step, dict) or any(
            key not in _OPTIONAL_STEP_DEFAULTS or value != _OPTIONAL_STEP_DEFAULTS[key]
            for key, value in step.items()
            if key not in {"goal", "gripper_opening", SPEED}
        ):
            raise ArmError("Use settled steps without waypoints, timing or acceleration overrides.")
        speed = step.get(SPEED)
        speed = MAX_SPEED if speed is None else _number(speed, 1, MAX_SPEED)
        if "gripper_opening" in step:
            if "goal" in step or len(steps) != 1:
                raise ArmError("Use one gripper action at a time. Verify contact before moving.")
            opening = _number(step["gripper_opening"], 0, 1)
            _check_jaw(state, opening)
            plan.append({"gripper_opening": opening, SPEED: speed})
            continue
        goal = step.get("goal")
        if not isinstance(goal, dict):
            raise ArmError("Missing RUA step goal.")
        if set(goal) == {"joints_degrees"}:
            target = _vector(goal["joints_degrees"], 5, 180)
            if len(steps) != 1 or sum(abs(a - b) for a, b in zip(target, joints, strict=True)) > 5:
                raise ArmError("Direct joint moves allow one step of up to 5° total travel.")
            plan.append({"joints_degrees": target, SPEED: speed})
            continue
        if set(goal) != {"position_mm", "orientation"} or not isinstance(goal["orientation"], dict):
            raise ArmError("Specify position_mm and orientation for each pose.")
        requested = _vector(goal["position_mm"], 3, 10000)
        distance = math.dist(requested, xyz)
        travel += distance
        if distance > 35 or travel > 75:
            raise ArmError("Pose travel exceeds 35 mm per step or 75 mm total.")
        (point,) = await _preview(tools, {"poses": [{"pose": {**goal, SPEED: speed}}]})
        if not point["within_tolerance"] or point["reason"] or point["error_mm"] > 2:
            raise ArmError("RUA could not preview an exact target. No motion sent.")
        target = point["joints_degrees"]
        if math.dist(point["xyz_mm"], requested) > 2 or _distance(joints, target) > 15:
            raise ArmError("Preview exceeds 2 mm target error or 15° joint change.")
        plan.append({**point, SPEED: speed})
        joints, xyz = target, point["xyz_mm"]
    return plan


def _monitor(state, before, target):
    if "gripper_opening" in target:
        start, end = before.gripper_opening, target["gripper_opening"]
        if not min(start, end) - 0.02 <= state.gripper_opening <= max(start, end) + 0.02:
            raise ArmError("Jaw moved outside the planned range. Inspect the gripper.")
    if (
        "gripper" not in target
        and "gripper_opening" not in target
        and abs(state.gripper_opening - before.gripper_opening) > 0.04
    ):
        raise ArmError("Unexpected jaw movement. Inspect the grasp.")
    goal = target.get("joints_degrees", _degrees(before.measured_joints))
    for start, end, current in zip(
        _degrees(before.measured_joints), goal, _degrees(state.measured_joints), strict=True
    ):
        if not min(start, end) - 3 <= current <= max(start, end) + 3:
            raise ArmError("Arm moved outside the planned joint range.")
    _tool_pose(state.tool)
    if math.dist(before.tool.position, state.tool.position) > 0.075:
        raise ArmError("Tool moved beyond the planned workspace.")


def _verify(state, before, target):
    _at_rest(state)
    _monitor(state, before, target)
    if "gripper_opening" in target and abs(state.gripper_opening - target["gripper_opening"]) > 0.04:
        raise ArmError("Jaw stopped short. Check for contact before any other motion.")
    if (
        "joints_degrees" in target
        and _distance(_degrees(state.measured_joints), target["joints_degrees"]) > 3
    ):
        raise ArmError("Final arm position differs from the planned target.")
    if "xyz_mm" in target and (
        math.dist(_mm(state.tool.position), target["xyz_mm"]) > 5
        or abs(math.sumprod(state.tool.quaternion, target["quaternion"])) < math.cos(0.05)
    ):
        raise ArmError("Final tool pose differs from the preview.")


class NativeTools:
    def __init__(self):
        self._pending = None
        self._active = None
        self._epoch = 0
        self._busy = False
        self._history = None
        self._jaw_uncertain = False

    def _check_contact(self, state):
        record = getattr(state, "last_command", None)
        jaw_record = getattr(getattr(record, "command", None), "kind", None) == "gripper"
        try:
            reached = _jaw_feedback(record)
        except ArmError:
            self._jaw_uncertain = True
            raise
        if jaw_record and not reached:
            self._jaw_uncertain = True
            raise ArmError("Previous jaw result uncertain. Inspect the gripper in RUA.")
        if self._jaw_uncertain:
            # A stop can replace the jaw record. Do not infer an empty grasp from a hold.
            if not jaw_record or not 1 - OPEN_TOLERANCE <= state.gripper_opening <= 1 + OPEN_TOLERANCE:
                raise ArmError("Jaw status uncertain. Secure any load and verify full opening in RUA.")
            self._jaw_uncertain = False

    async def read(self, name, args):
        if name not in {"observe_robot", "preview_pose"} or not isinstance(args, dict):
            raise ArmError("Expected a read-only RUA tool.")
        _json(args)
        async with connection() as (client, arm, _, _):
            async with asyncio.timeout(14):
                if name == "preview_pose":
                    return {"results": await _preview(_tools(client, arm), args)}
                if args.get("source") == "last_job_run":
                    return {
                        "last_job_run": self._history,
                        "images": "Refer to the live camera and notebook.",
                    }
                if args == {"source": "current"}:
                    joint_names = (await client.state()).joint_names
                else:
                    result = await _tools(client, arm).execute_one(_call(name, args))
                    _success(result)
                    joint_names = result.data["joint_names"]
                state = await _stationary(arm)
                return {
                    **_facts(state),
                    "joint_names": joint_names,
                    "units": "World XYZ in millimeters, joints in degrees, quaternion xyzw, jaw 0 closed to 1 open.",
                }

    async def prepare(self, name, args):
        return await self._prepare(name, args)

    async def prepare_translation(self, axis: int, delta_mm: float) -> dict:
        """Bind a relative request to the same measured pose used for its RUA preview."""
        return await self._prepare("run_job", {}, translation=(axis, delta_mm))

    async def _prepare(self, name, args, *, translation=None):
        if self._busy or name not in {"run_job", "rehome"} or not isinstance(args, dict):
            raise ArmError("A motion plan is unavailable.")
        self._pending = None
        self._epoch += 1
        epoch = self._epoch
        args = json.loads(_json(args))
        if translation is not None:
            axis, delta_mm = translation
            if type(axis) is not int or axis not in (0, 1, 2):
                raise ArmError("Select one robot axis, X, Y or Z.")
            delta_mm = _number(delta_mm, -35, 35)
            if not delta_mm:
                raise ArmError("Translation requires a nonzero distance.")
            if axis == 2 and delta_mm == 20:
                raise ArmError("Use the dedicated empty-gripper lift for a 20 mm rise.")
        async with connection() as (client, arm, identity, control):
            if not control:
                raise ArmError("The signed-in RUA account lacks control permission.")
            async with asyncio.timeout(12):
                state = await _stationary(arm, verify=_at_rest)
                self._check_contact(state)
                if translation is not None:
                    target = _mm(state.tool.position)
                    target[axis] += delta_mm
                    goal = {
                        "position_mm": target,
                        "orientation": {"quaternion": list(state.tool.quaternion)},
                    }
                    args = {
                        "purpose": f"Move {delta_mm:+g} mm along the robot {'XYZ'[axis]} axis.",
                        "steps": [{"goal": goal}],
                    }
                speed = (await client.state()).max_joint_speed
                plan = await _plan(_tools(client, arm), state, name, args, speed)
                _unchanged(state, await _feedback(arm))
        if epoch != self._epoch:
            raise ArmError("Planning interrupted. No move sent.")
        prepared = {
            **_facts(state),
            "name": name,
            "args": args,
            "robot": identity["robot"],
            "preview": plan,
            "id": str(uuid4()),
            "summary": "Return to home and restore saved jaw opening."
            if name == "rehome"
            else f"{len(plan)} step(s) at up to {MAX_SPEED:g}°/s. {args['purpose']}",
        }
        self._pending = (_json(prepared), identity, state, time.monotonic() + MAX_PLAN_SECONDS)
        return prepared

    async def stop(self):
        self._epoch += 1
        self._pending = None
        if self._active:
            tools, arm = self._active
            try:
                async with asyncio.timeout(3):
                    _, result = await asyncio.gather(
                        tools.cancel_active_jobs(),
                        tools.execute_one(_call("stop", {})),
                        return_exceptions=True,
                    )
                    if isinstance(result, BaseException) or result.is_error or result.interrupted:
                        raise ArmError("Brake refused.")
                    first = await _feedback(arm)
                    while True:
                        await asyncio.sleep(0.05)
                        state = await _feedback(arm)
                        if (
                            not state.active_command
                            and state.mode == "holding"
                            and state.sampled_unix_nano != first.sampled_unix_nano
                        ):
                            break
            except Exception as exc:
                raise ArmError(
                    "RUA stop unconfirmed. Inspect the arm and use the physical cutoff."
                ) from exc

    async def execute(self, name, args, prepared, guard):
        pending, self._pending = self._pending, None
        if self._busy or not pending or not callable(guard):
            raise ArmError("No active RUA plan.")
        snapshot, binding, initial, expiry = pending
        request = json.loads(snapshot)
        if (
            _json(prepared) != snapshot
            or name != request["name"]
            or _json(args) != _json(request["args"])
        ):
            raise ArmError("Request differs from the planned action.")
        epoch = self._epoch

        def check():
            if epoch != self._epoch:
                raise ArmError("Native job interrupted.")
            guard()

        self._busy = True
        try:
            check()
            async with connection() as (client, arm, identity, control):
                if not control or identity != binding or time.monotonic() >= expiry:
                    raise ArmError("The RUA assignment changed or the plan expired.")
                check()
                tools = _tools(client, arm)
                async with asyncio.timeout(100), client.session(client="LabAgent", record=True):
                    state = initial
                    runs = []
                    try:
                        for target in request["preview"]:
                            if name == "rehome":
                                cap = _number((await client.state()).max_joint_speed, 0.001, 2.5)
                                if round(math.degrees(cap), 2) != target["max_speed_deg_s"]:
                                    raise ArmError("RUA speed cap changed.")
                            before = await _feedback(arm)
                            _unchanged(state, before)
                            self._check_contact(before)
                            if name == "rehome":
                                _check_home(before, target["joints_degrees"])
                                if (
                                    not before.rest_pose
                                    or _degrees(before.rest_pose) != target["joints_degrees"]
                                ):
                                    raise ArmError("The saved home pose changed.")
                                params = {}
                            else:
                                if "gripper_opening" in target:
                                    _check_jaw(before, target["gripper_opening"])
                                action = (
                                    {"goal": {"joints_degrees": target["joints_degrees"]}}
                                    if "joints_degrees" in target
                                    else {"gripper_opening": target["gripper_opening"]}
                                )
                                params = {
                                    "steps": [{**action, SPEED: target[SPEED]}],
                                    "purpose": request["args"]["purpose"],
                                }
                            check()
                            if not runs and time.monotonic() >= expiry:
                                raise ArmError("Motion plan expired before submission.")
                            self._active = (tools, arm)
                            self._jaw_uncertain = name == "rehome" or "gripper_opening" in target
                            result = await self._run(
                                tools, arm, _call(name, params), before, target, check
                            )
                            if name == "run_job":
                                run = result.job_run
                                if run:
                                    _check_result(run, "native job", run.id)
                                    if "gripper_opening" in target and not all(
                                        _jaw_feedback(action.record) for action in run.steps[0]
                                    ):
                                        raise ArmError(
                                            "Missing jaw completion feedback. Inspect the gripper."
                                        )
                                    runs.append(run.id)
                                else:
                                    _success(result)
                                    raise ArmError("Missing RUA job record. Inspect the arm.")
                            _success(result)
                            state = await _stationary(
                                arm,
                                revision=before.revision,
                                previous=before,
                                guard=check,
                                verify=_at_rest,
                            )
                            _verify(state, before, target)
                            _jaw_feedback(getattr(state, "last_command", None))
                            self._jaw_uncertain = False
                            check()
                        self._history = {**_facts(state), "name": name, "runs": runs, "completed": True}
                        return copy.deepcopy(self._history)
                    except BaseException as original:
                        try:
                            await asyncio.shield(self.stop())
                        except ArmError as stop_error:
                            if isinstance(original, ArmError):
                                raise ArmError(f"{stop_error} {original}") from original
                            raise
                        raise
                    finally:
                        self._active = None
        finally:
            self._busy = False

    async def _run(self, tools, arm, call, before, target, check):
        async def submit():
            check()
            return await tools.execute_one(call, expected_revision=before.revision)

        task = asyncio.create_task(submit())
        try:
            async with asyncio.timeout(30):
                while not task.done():
                    await asyncio.wait([task], timeout=0.1)
                    check()
                    if not task.done():
                        current = await _feedback(arm, monitoring=True)
                        if current.revision != before.revision:
                            raise ArmError("Arm revision changed during motion.")
                        _monitor(current, before, target)
                return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
