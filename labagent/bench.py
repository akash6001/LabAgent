"""Local single-operator state machine for direct voice and manual bench control."""

import asyncio
import json
import math
import time
from collections import deque
from pathlib import Path

from . import vision
from .arm import Arm, ArmError, _stationary, _unchanged, connection
from .live import LiveSession, model_config
from .native import NativeTools
from .notebook import Notebook
from .sight import describe
from .teach import Teacher
from .viewer import ViewerClient, ViewerRefused

FRESH_SECONDS = 1.75
PHONE_SECONDS = 1.5
PAIR_SECONDS = 0.65
APPROVAL_SECONDS = 45
VIEWER_ACTIONS = {"viewer_task": "task", "pick_cylinder": "pickup", "dry_transfer": "dry_transfer"}


class Bench:
    def __init__(self, root: Path):
        self.root = root
        self.book = Notebook(root)
        self.arm = Arm(root / "arm.json")
        self.native = NativeTools()
        self.viewer = ViewerClient()
        self.viewer_running = False
        self.refresh_wrist = None
        self.viewer_preparing = False
        self.require_pair = False
        self.native_running = False
        self.teacher = Teacher(self.arm.path)
        self.live = LiveSession(self.voice, self.emit)
        self.config = root / "bench.json"
        self.camera = (
            vision.Vision(json.loads(self.config.read_text())) if self.config.exists() else None
        )
        self.frame = self.baseline = None
        self._phone = None
        self.phone_time = 0.0
        self.phone_seq = 0
        self._comparing = asyncio.Lock()
        self.input = None
        self.sighted = self.approved_until = 0
        self.tags = {}
        self.analysis = {}
        self.issue = ""
        self.motion = self.watch = None
        self.phase = "Idle"
        self._lifted = False
        self._last_lift = None
        self.teaching = self.approving = False
        self.latched = self.book.needs_inspection()
        if self.latched:
            self.phase = "Stopped"
        self.levels = deque(maxlen=4)
        self.generation = 0
        self.source = None
        self.approved_action = None
        self.device = {}
        self.probing = False
        self._frames = asyncio.Lock()

    @property
    def busy(self):
        return self.motion is not None and not self.motion.done()

    @property
    def fresh(self):
        return self.frame is not None and time.monotonic() - self.sighted < FRESH_SECONDS

    def status(self):
        trial, lift = self._last_lift or (None, None)
        return {
            "source": self.source,
            "approved_action": self.approved_action if self.approved_until > time.monotonic() else None,
            "camera_source": self.input,
            "robot": self.device,
            "last_lift": lift if trial == self.book.trial else None,
            "phase": self.phase,
            "running": self.busy,
            "latched": self.latched,
            "approved": max(0, math.ceil(self.approved_until - time.monotonic())),
            "camera": self.fresh,
            "phone": self.phone_status(),
            "calibrated": self.camera is not None,
            "tags": self.tags if self.fresh else {},
            "analysis": self.analysis if self.fresh else {},
            "issue": self.issue,
            "baseline": bool(self.baseline),
            "trial": self.book.trial,
            "gpt": self.live.configured,
            "models": model_config(),
            "connected": self.live.connected,
            "teacher": self.teacher.status(),
        }

    def phone_status(self):
        age = time.monotonic() - self.phone_time if self._phone else None
        return {
            "online": age is not None and 0 <= age < PHONE_SECONDS,
            "age_ms": int(age * 1000) if age is not None else None,
            "seq": self.phone_seq,
        }

    async def ingest_phone(self, data):
        received = time.monotonic()
        if (
            len(data) > 2_097_152
            or not data.startswith(b"\xff\xd8\xff")
            or not data.endswith(b"\xff\xd9")
        ):
            raise ValueError("Expected a phone JPEG up to 2 MiB.")
        await asyncio.to_thread(vision._frame, data)
        if received > self.phone_time:
            self._phone, self.phone_time = data, received
            self.phone_seq += 1

    def phone_frame(self):
        return self._phone if self.phone_status()["online"] else None

    def phone_reference(self):
        """Latest validated upload for context only. Never renew its timestamp."""
        if self._phone is not None:
            return self._phone, max(0.0, time.monotonic() - self.phone_time)
        return None

    def paired_phone(self):
        if self.input == "wrist" and self.fresh and abs(self.sighted - self.phone_time) <= PAIR_SECONDS:
            return self.phone_frame()
        return None

    async def inspect_views(self, *, both=False):
        self.check_camera()
        if self._comparing.locked():
            raise ArmError("A camera observation is already running.")
        async with self._comparing:
            frame, trial, stamp = self.frame, self.book.trial, self.sighted
            phone = self.paired_phone()
            if both and not phone:
                raise ArmError("Waiting for a fresh wrist and phone pair.")
            views = [self.input or "primary"]
            if phone:
                views.append("phone")
                observation = await describe(frame, phone=phone)
            else:
                observation = await describe(frame)
            if phone:
                self.book.add("reference", "Phone view for camera comparison.", image=phone, trial=trial)
            self.book.add(
                "vision",
                "Camera description (unverified) · " + observation,
                {"views": views},
                image=frame,
                trial=trial,
            )
            return {
                "observation": observation,
                "views": views,
                "frame_age_s": round(time.monotonic() - stamp, 1),
                "verified": False,
            }

    async def probe(self):
        if self.probing or self.busy or self.approved_until > time.monotonic():
            return
        self.probing = True
        try:
            async with asyncio.timeout(12):
                self.device = await self.arm.probe()
        except (ArmError, TimeoutError) as exc:
            self.device = {"ready": False, "reason": str(exc) or "RUA status timed out."}
        finally:
            self.probing = False

    async def emit(self, kind, text):
        if kind in ("live_closed", "live_error") and self.source == "voice":
            await self.interrupt("Voice connection interrupted.")
        self.book.add(kind, text)

    def _inspect(self, data):
        markers = vision.detect_markers(data)
        result, issue = {}, ""
        if self.camera:
            try:
                result = self.camera.inspect(data, baseline=self.baseline)
            except ValueError as exc:
                issue = str(exc)
        return markers, result, issue

    async def ingest(self, data, source="usb", *, captured=None):
        if self._frames.locked():
            raise ValueError("A camera frame is being processed.")
        if source not in {"usb", "wrist"}:
            raise ValueError("Unknown video source.")
        if self.input != source:
            self.idle()
            if self.camera and source == "wrist":
                raise ValueError("Fixed bench calibration requires the original stationary USB camera.")
            self.baseline = self.frame = None
            self.input = source
        async with self._frames:
            received = time.monotonic() if captured is None else captured
            try:
                tags, result, issue = await asyncio.to_thread(self._inspect, data)
            except Exception as exc:
                self.frame = None
                self.issue = str(exc) if isinstance(exc, ValueError) else "Frame analysis failed."
                raise ValueError(self.issue) from exc
            self.tags, self.analysis, self.issue = tags, result, issue
            level = result.get("level")
            if level and level.get("ok") and not self.busy:
                if received - self.sighted > 0.8:
                    self.levels.clear()
                self.levels.append((received, level["row_px"]))
                rows = [y for _, y in self.levels]
                if len(rows) < 4 or received - self.levels[0][0] < 0.4 or max(rows) - min(rows) > 2:
                    level.update(
                        ok=False,
                        reason="Waiting for a steady liquid level",
                        ml=None,
                        uncertainty_ml=None,
                    )
            else:
                self.levels.clear()
                if level and self.busy:
                    level.update(
                        ok=False, reason="Wait for the arm to settle", ml=None, uncertainty_ml=None
                    )
            self.frame, self.sighted = data, received

    def idle(self):
        if self.busy or self.approving or self.teaching or self.approved_until > time.monotonic():
            raise ValueError("Finish or cancel the pending operation first.")

    def check_camera(self):
        if not self.fresh:
            raise ArmError("A fresh camera view is required.")

    def guard(self):
        if self.latched:
            raise ArmError("Stop is latched. Inspect the bench.")
        try:
            self.check_camera()
            if self.source == "voice" and not self.live.connected:
                raise ArmError("Voice link lost.")
            if self.require_pair and self.paired_phone() is None:
                raise ArmError("Lost the paired phone view during the dry transfer.")
            if self.source == "trial" and (self.live.connected or self.paired_phone() is None):
                raise ArmError("The supervised trial lost its paired camera view or exclusive control.")
        except ArmError as exc:
            if self.viewer_running and self.viewer.refuse_pending(str(exc)):
                raise ViewerRefused(str(exc)) from None
            raise
        if self.camera:
            if self.issue:
                raise ArmError(self.issue)
            # The source is expected to leave its stand after pickup.
            for name in (
                ["beaker"] if self._lifted or self.phase in {"close", "lift"} else ["beaker", "vinegar"]
            ):
                vessel = self.analysis.get("vessels", {}).get(name)
                if not vessel or not vessel["ok"]:
                    raise ArmError((vessel or {}).get("reason") or f"Cannot verify {name}.")

    def calibrate(self):
        self.idle()
        self.check_camera()
        if self.input != "usb":
            raise ValueError("Use a fixed USB camera for a table reference.")
        if self.camera:
            raise ValueError("A reference already exists. Back up bench.json before replacing it.")
        config = vision.teach(self.frame)
        with self.config.open("x") as f:
            json.dump(config, f, indent=2)
        self.camera = vision.Vision(config)
        self.book.add("setup", "Bench reference saved. Marker checks active.", image=self.frame)
        self.analysis = self.camera.inspect(self.frame)

    async def approve(self, source, operation="pour"):
        self.idle()
        if operation not in {"pour", "lift"} or (operation == "lift" and source != "voice"):
            raise ArmError("Invalid motion or control source.")
        if source not in {"voice", "panel"}:
            raise ValueError("Select a command source.")
        if self.latched:
            raise ArmError("Inspect the bench and clear the stop before continuing.")
        stamp = self.generation
        self.approving = True
        try:
            self.phase = "Preview"
            self.source = source
            self._lifted = False
            self.guard()
            await self.probe()
            prefix = "lift_" if operation == "lift" else ""
            if self.probing or not self.device.get(prefix + "ready"):
                raise ArmError(
                    self.device.get(prefix + "reason")
                    or self.device.get("reason")
                    or "Wait for the RUA readiness check."
                )
            if stamp != self.generation:
                raise ArmError("Permission cancelled.")
            if source == "voice" and not self.live.connected:
                raise ArmError("Connect GPT-Live before authorizing voice control.")
            self.guard()
            if source == "panel":
                self.book.add(
                    "approval", f"One manual {operation} authorized for {APPROVAL_SECONDS} seconds."
                )
            else:
                self.book.add("preflight", f"Checked the spoken {operation} against live feedback.")
            self.source = source
            self.approved_action = operation
            self.approved_until = time.monotonic() + APPROVAL_SECONDS
        finally:
            self.approving = False
            if not self.approved_until:
                self.source = None
            if not self.latched:
                self.phase = "Idle"

    async def interrupt(self, reason):
        """An automatic link loss before dispatch cancels the request without braking."""
        if self.busy:
            if self.viewer_running and self.viewer.refuse_pending(reason):
                return
            return await self.stop(reason)
        self.generation += 1
        self.approved_until = 0
        self.approved_action = self.source = None
        if not self.latched:
            self.phase = "Idle"
        self.book.add("cancelled", f"{reason} Cancelled before dispatch. No motion submitted.")

    async def stop(self, reason):
        self.generation += 1
        self.approved_until = 0
        self.source = None
        self.latched = True
        self.phase = "Stopped"
        try:
            if self.viewer_running:
                await self.viewer.stop()
            elif self.native_running:
                await self.native.stop()
            elif self.busy:
                await self.arm.stop()
        except ArmError as exc:
            self.book.add("fault", str(exc))
            raise
        finally:
            self.book.add("stop", reason + " Check the arm and any liquid flow in person.")
        return {"message": "Software stop latched. Check the arm. No automatic restart."}

    async def wrist_watch(self):
        next_idle_check = 0.0
        while True:
            await asyncio.sleep(0.18)
            now = time.monotonic()
            idle = (
                not self.busy
                and not self.approving
                and not self.teaching
                and not self.approved_until
                and not self.camera
                and self.input in (None, "wrist")
                and now >= next_idle_check
            )
            if (
                (idle or self.viewer_preparing or self.viewer_running)
                and self.refresh_wrist
                and now - self.sighted > 0.65
            ):
                next_idle_check = now + 1
                await self.refresh_wrist()

    async def monitor(self):
        while True:
            await asyncio.sleep(0.12)
            if not self.busy and self.approved_until and self.approved_until <= time.monotonic():
                self.source = None
                self.approved_until = 0
                self.book.add("expiry", "Permission expired. No action taken.")
            if (
                self.busy or self.approved_until or (self.approving and self.phase == "Preview")
            ) and not self.latched:
                try:
                    self.guard()
                except ArmError as exc:
                    try:
                        await self.interrupt(str(exc))
                    except ArmError as error:
                        self.book.add("fault", str(error))

    def start(self, source, operation="pour"):
        if self.busy or self.approving or self.teaching:
            raise ArmError("Another operation is in progress.")
        if (
            self.source != source
            or self.approved_action != operation
            or self.approved_until <= time.monotonic()
        ):
            raise ArmError(f"Authorize one {source} {operation} on the local console first.")
        self.approved_until = 0
        try:
            self.guard()
        except ArmError:
            self.source = None
            raise
        label = "a 20 mm unloaded lift" if operation == "lift" else "the taught pick and pour"
        self.book.add("start", f"{source.capitalize()} requested {label}.", image=self.frame)
        self.analysis.pop("level", None)
        self.analysis.pop("reaction", None)
        self.levels.clear()
        self.baseline = self.frame
        if operation == "lift":
            self._last_lift = None
            self.phase = "Checking lift"
        else:
            self.phase = "Starting"
        self.motion = asyncio.create_task(self._run(operation))

    async def _progress(self, stage):
        if stage == "raised":
            # Publish just one lift outcome, with its measurements, on return.
            self.guard()
            return
        self.phase = stage
        self.guard()
        self.book.add(
            "motion", f"Confirmed {stage}.", image=self.frame if stage in {"lift", "tilt"} else None
        )
        if stage == "lift" and not self._lifted:
            self._lifted = True

    async def _run(self, operation):
        self._lifted = False
        result = None
        try:
            self.guard()
            if operation == "lift":
                result = await self.arm.lift(self._progress, guard=self.guard)
                if (
                    not isinstance(result, dict)
                    or not isinstance(result.get("run_id"), str)
                    or not result["run_id"].strip()
                    or any(
                        type(result.get(key)) not in (int, float) or not math.isfinite(result[key])
                        for key in ("start_z_mm", "end_z_mm", "rise_mm")
                    )
                    or result["rise_mm"] <= 0
                    or not math.isclose(
                        result["end_z_mm"] - result["start_z_mm"], result["rise_mm"], abs_tol=0.002
                    )
                ):
                    raise ArmError("Lift measurements unconfirmed. Inspect the arm and RUA history.")
                msg = (
                    f"RUA measured a rise of {result['rise_mm']:g} mm. "
                    f"Tool Z went from {result['start_z_mm']:g} mm to "
                    f"{result['end_z_mm']:g} mm. Run {result['run_id']}."
                )
            else:
                await self.arm.pour(self._progress, guard=self.guard)
                msg = "Pour complete. Arm home."
            self.guard()
            self.phase = "Complete"
            self.book.add("complete", msg, result, image=self.frame)
            if operation == "lift":
                self._last_lift = (self.book.trial, result)
            return result
        except Exception as exc:  # noqa: BLE001 - an unknown motion result must block further commands
            self.latched = True
            self.phase = "Stopped"
            msg = str(exc) if isinstance(exc, ArmError) else "Controller fault. Check the arm in person."
            self.book.add("fault", msg, image=self.frame)
        finally:
            self.source = None
            self.device["ready"] = False
            self.device["lift_ready"] = False
            self.device["reason"] = "Refresh the arm before another run."

    def observe(self):
        self.check_camera()
        result = []
        if not self.baseline:
            self.baseline = self.frame
            self.book.add("observe", "Camera baseline saved.", image=self.frame)
            result.append("Baseline saved.")
        else:
            self.book.add("observe", "Operator requested a camera observation.", image=self.frame)
            result.append("Image saved.")
        reading = self.analysis.get("level", {})
        change = self.analysis.get("reaction", {})
        if reading.get("ok"):
            text = (
                f"Estimated cylinder level {reading['ml']:.2f} mL "
                f"(image uncertainty ±{reading['uncertainty_ml']:.2f} mL)."
            )
            self.book.add("level", text, reading, self.frame)
            result.append(text)
        if change.get("ok"):
            text = f"{change['changed_pct']:g}% of the reaction region changed from baseline."
            self.book.add("reaction", text, change, self.frame)
            result.append(text)
        if not change.get("ok") and not reading.get("ok"):
            result.append("No verified numerical reading.")
        return {"message": " ".join(result)}

    async def _check_transfer(self, arm, before):
        from .trial_vision import assess
        from .trials import changed, signature

        self.guard()
        wrist, phone = self.frame, self.paired_phone()
        if not phone:
            raise ArmError("Both views are required for a dry transfer.")
        pair = signature(wrist, phone)
        view = await assess(wrist, phone)
        self.guard()
        self.book.add("inspection", view["description"], view, phone)
        if (
            view["hands_near"] is not False
            or view["source_visible"] is not True
            or view["receiver_visible"] is not True
            or view["grasp_verified"] is not (before.gripper_opening < 0.98)
        ):
            raise ArmError(view["reason"] or "Cannot verify both cylinders, grip and clearance.")
        # The observer can take several seconds. Recheck the arm on the same subscription.
        after = await _stationary(
            arm,
            revision=before.revision,
            newer_than=int(before.sampled_unix_nano.root),
            guard=self.guard,
        )
        _unchanged(before, after)
        self.guard()
        if (before.gripper_opening < 0.98) != (after.gripper_opening < 0.98) or changed(
            pair, signature(self.frame, self.paired_phone())
        ):
            raise ArmError("Grip or scene changed during inspection. No transfer submitted.")

    async def _request_motion(self, name, args, *, source="voice"):
        """Check a single operator request against live state and use its exact plan once."""
        self.idle()
        if source == "terminal":
            if name != "viewer_task":
                raise ArmError("Unsupported viewer task.")
        elif source == "trial":
            if name != "pick_cylinder" or self.live.connected:
                raise ArmError("Only an exclusive supervised pickup is available here.")
        elif source != "voice" or not self.live.connected:
            raise ArmError("Connect voice first.")
        self._lifted = False
        self.phase = "Preview"
        self.source = source
        self.approving = True
        stamp = self.generation
        try:
            if name in VIEWER_ACTIONS and self.input == "wrist" and self.refresh_wrist:
                if not self.fresh:
                    self.phase = "Refreshing wrist"
                    await self.refresh_wrist()
                    if self.generation != stamp:
                        raise ArmError("Motion request interrupted.")
                    self.phase = "Preview"
                self.viewer_preparing = True
            self.guard()
            if name in VIEWER_ACTIONS:
                instruction = args.get("instruction", "")
                if self.input != "wrist":
                    raise ArmError("Connect the RUA wrist camera to run a viewer task.")
                if (
                    set(args) - {"instruction"}
                    or not isinstance(instruction, str)
                    or (name != "pick_cylinder" and not instruction.strip())
                    or len(instruction) > 1500
                ):
                    raise ArmError("Invalid viewer instruction.")
                self.require_pair = name == "dry_transfer"
                self.guard()
                async with connection() as (_, arm, identity, control):
                    state = await _stationary(arm)
                    if not control or state.mode != "holding" or state.active_command:
                        raise ArmError("The assigned arm must be enabled and holding still.")
                    if name == "pick_cylinder" and state.gripper_opening < 0.98:
                        raise ArmError(
                            "Pickup requires fully open empty jaws. Leave any existing grip alone."
                        )
                    if name == "dry_transfer":
                        await self._check_transfer(arm, state)
                plan = {
                    "identity": identity,
                    "summary": "RUA viewer · " + (instruction or "Supervised cylinder pickup."),
                    "phone": (self.phone_reference() if name == "viewer_task" else self.paired_phone())
                    is not None,
                }
            elif name == "move_relative":
                plan = await self.native.prepare_translation(**args)
                name, args = "run_job", plan["args"]
            else:
                plan = await self.native.prepare(name, args)
            if self.generation != stamp:
                raise ArmError("Motion request interrupted.")
            self.guard()
            self.book.add("preview", plan["summary"], plan)
            start_id = self.book.add("start", plan["summary"], plan, self.frame)
            self.analysis.pop("level", None)
            self.levels.clear()
            self.phase = "Executing"
            self.native_running = True
            self.viewer_running = name in VIEWER_ACTIONS
            self.motion = asyncio.create_task(self._run_native(name, args, plan, start_id))
        finally:
            self.viewer_preparing = False
            self.approving = False
            if not self.native_running:
                self.require_pair = False
                self.source = None
                if not self.latched:
                    self.phase = "Idle"
        try:
            return await asyncio.shield(self.motion)
        except asyncio.CancelledError:
            if self.native_running:
                await self.stop("Native tool connection lost.")
            raise

    async def _run_native(self, name, args, plan, start_id):
        try:
            if name in VIEWER_ACTIONS:
                views = {"phone_frame": self.paired_phone} if plan.get("phone") else {}
                if name == "viewer_task" and self.phone_reference() is not None:
                    views = {"phone_frame": self.phone_reference}
                delegate = getattr(self.viewer, VIEWER_ACTIONS[name])
                try:
                    self.guard()
                    result = await delegate(plan["identity"], self.guard, **views, **args)
                except ViewerRefused as exc:
                    detail = f"{exc} No request submitted."
                    self.book.add("refused", detail, {"viewer_start": start_id, "submitted": False})
                    if not self.latched:
                        self.phase = "Idle"
                    return {"error": detail, "submitted": False, "retry": False}
                self.guard()
                if result["outcome"] != "completed":
                    raise ArmError(
                        f"Viewer {result['outcome']} ({result['run_id']}). {result['message']}"
                    )
                self.phase = "Viewer finished"
                self.book.add(
                    "viewer_result",
                    "Viewer reported (unverified) · " + result["message"],
                    result,
                    self.frame,
                )
                return result
            self.guard()
            result = await self.native.execute(name, args, plan, self.guard)
            self.guard()
            self.phase = "Complete"
            self.book.add("complete", f"RUA confirmed {name}.", result, self.frame)
            return result
        except Exception as exc:  # noqa: BLE001 - all unknown hardware outcomes must latch
            self.latched = True
            self.phase = "Stopped"
            detail = (
                str(exc)
                if isinstance(exc, ArmError)
                else "Unknown outcome. Check the arm before continuing."
            )
            self.book.add("fault", detail, image=self.frame)
            return {"error": detail, "retry": False}
        finally:
            self.native_running = self.viewer_running = self.require_pair = False
            self.source = None
            self.device = {"ready": False, "reason": "Refresh feedback after motion."}

    async def voice(self, name, args):
        try:
            if name in {"observe_robot", "preview_pose"}:
                result = await self.native.read(name, args)
                self.book.add(
                    "tool",
                    "Read arm feedback." if name == "observe_robot" else "Checked pose feasibility.",
                    image=self.frame if self.fresh and name == "observe_robot" else None,
                )
                return result
            if name in VIEWER_ACTIONS or name in {"run_job", "rehome", "move_relative"}:
                return await self._request_motion(name, args)
            if name in {"record_note", "record_measurements"}:
                if not self.live.connected:
                    raise ArmError("Voice link lost.")
                if name == "record_note" and set(args) == {"note"}:
                    entry = self.book.add("note", args["note"])
                    return {"message": "Note saved.", "entry_id": entry, "trial": self.book.trial}
                if name == "record_measurements" and set(args) == {"vinegar_ml", "bubbles"}:
                    current = next(row for row in self.book.trials() if row["id"] == self.book.trial)
                    for field in ("vinegar_ml", "bubbles"):
                        if current[field] is not None and args[field] != current[field]:
                            raise ValueError(
                                "This trial already has a different reading. Edit the trial in the notebook."
                            )
                    self.book.update_trial(
                        self.book.trial, title=current["title"], mass=current["mass"], **args
                    )
                    self.book.add(
                        "measurements",
                        f"Operator recorded {args['vinegar_ml']:g} mL of vinegar and {args['bubbles']} bubbles in the first 10 seconds.",
                        args,
                    )
                    return {
                        "message": "Recorded measurements and updated the graph.",
                        "trial": self.book.trial,
                        **args,
                    }
                raise ValueError("Incomplete notebook entry.")
            if args:
                raise ValueError("Unexpected parameters.")
            if name == "inspect_camera":
                return await self.inspect_views()
            if name == "stop":
                return await self.stop("Voice stop requested.")
            if name == "status":
                if not self.busy and not self.approving:
                    await self.probe()
                s = self.status()
                return {
                    k: s[k]
                    for k in (
                        "robot",
                        "last_lift",
                        "phase",
                        "running",
                        "latched",
                        "camera",
                        "calibrated",
                        "models",
                        "source",
                        "issue",
                        "camera_source",
                    )
                }
            if name in {"pour", "lift"}:
                if not self.live.connected:
                    raise ArmError("Voice link lost.")
                await self.approve("voice", name)
                self.start("voice", name)
                return {"message": f"Checking the {name}.", "pending": True}
            if name == "observe":
                return self.observe()
            if name == "report":
                return {"report_id": self.book.report(), "message": "Report saved to the notebook."}
            raise ValueError("Unknown operation.")
        except (ArmError, ValueError) as exc:
            self.book.add("refused", str(exc))
            return {"error": str(exc)}
