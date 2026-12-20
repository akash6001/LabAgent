"""Local single-operator state machine for direct voice and manual bench control."""

import asyncio
import json
import math
import time
from collections import deque
from pathlib import Path

from . import vision
from .arm import Arm, ArmError, _stationary, connection
from .live import LiveSession, model_config
from .native import NativeTools
from .notebook import Notebook
from .sight import describe
from .teach import Teacher
from .viewer import ViewerClient

FRESH_SECONDS = 1.75
APPROVAL_SECONDS = 45


class Bench:
    def __init__(self, root: Path):
        self.root = root
        self.book = Notebook(root)
        self.arm = Arm(root / "arm.json")
        self.native = NativeTools()
        self.viewer = ViewerClient()
        self.viewer_running = False
        self.native_running = False
        self.teacher = Teacher(self.arm.path)
        self.live = LiveSession(self.voice, self.emit)
        self.config = root / "bench.json"
        self.camera = (
            vision.Vision(json.loads(self.config.read_text())) if self.config.exists() else None
        )
        self.frame = self.baseline = None
        self.input = None
        self.sighted = self.approved_until = 0
        self.tags = {}
        self.analysis = {}
        self.issue = ""
        self.motion = self.watch = None
        self.phase = "Idle"
        self._lifted = False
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
        self._messages = set()

    @property
    def busy(self):
        return self.motion is not None and not self.motion.done()

    @property
    def fresh(self):
        return self.frame is not None and time.monotonic() - self.sighted < FRESH_SECONDS

    def status(self):
        return {
            "source": self.source,
            "approved_action": self.approved_action if self.approved_until > time.monotonic() else None,
            "camera_source": self.input,
            "robot": self.device,
            "phase": self.phase,
            "running": self.busy,
            "latched": self.latched,
            "approved": max(0, math.ceil(self.approved_until - time.monotonic())),
            "camera": self.fresh,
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

    def say(self, message):
        if self.live.connected:
            task = asyncio.create_task(self.live.notify(message))
            self._messages.add(task)
            task.add_done_callback(self._messages.discard)

    def _inspect(self, data):
        markers = vision.detect_markers(data)
        result, issue = {}, ""
        if self.camera:
            try:
                result = self.camera.inspect(data, baseline=self.baseline)
            except ValueError as exc:
                issue = str(exc)
        return markers, result, issue

    async def ingest(self, data, source="usb"):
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
            received = time.monotonic()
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
        self.check_camera()
        if self.source == "voice" and not self.live.connected:
            raise ArmError("Voice link lost.")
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
                        self.say(str(error))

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
        self.phase = "Starting"
        self.motion = asyncio.create_task(self._run(operation))

    async def _progress(self, stage):
        self.phase = stage
        self.guard()
        self.book.add(
            "motion", f"Confirmed {stage}.", image=self.frame if stage in {"lift", "tilt"} else None
        )
        if stage == "lift" and not self._lifted:
            self._lifted = True
            self.say("The lift is complete. Moving over the open cup.")
        if stage == "tilt":
            self.say("The tilt is complete. Returning the tube.")

    async def _run(self, operation):
        self._lifted = False
        try:
            self.guard()
            if operation == "lift":
                await self.arm.lift(self._progress, guard=self.guard)
                msg = "The requested 20 mm lift finished within the checked limits. The arm is holding."
            else:
                await self.arm.pour(self._progress, guard=self.guard)
                msg = "Taught sequence complete. The arm returned home."
            self.guard()
            self.phase = "Complete"
            self.book.add("complete", msg, image=self.frame)
            self.say(msg)
        except Exception as exc:  # noqa: BLE001 - an unknown motion result must block further commands
            self.latched = True
            self.phase = "Stopped"
            msg = str(exc) if isinstance(exc, ArmError) else "Controller fault. Check the arm in person."
            self.book.add("fault", msg, image=self.frame)
            self.say(msg)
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

    async def _request_motion(self, name, args):
        """Check the explicit voice request against live state and use its exact plan once."""
        self.idle()
        if not self.live.connected:
            raise ArmError("Connect voice first.")
        self._lifted = False
        self.phase = "Preview"
        self.source = "voice"
        self.approving = True
        stamp = self.generation
        try:
            self.guard()
            if name == "pick_cylinder":
                if args or self.input != "wrist":
                    raise ArmError("Use the RUA wrist view for a cylinder pickup.")
                async with connection() as (_, arm, identity, control):
                    state = await _stationary(arm)
                    if not control or state.mode != "holding" or state.active_command:
                        raise ArmError("The assigned arm must be enabled and holding still.")
                    if state.gripper_opening < 0.98:
                        raise ArmError(
                            "Pickup requires fully open empty jaws. Leave any existing grip alone."
                        )
                plan = {
                    "identity": identity,
                    "summary": "Astra viewer pickup, 10 mm test lift and hold.",
                }
            else:
                plan = await self.native.prepare(name, args)
            if self.generation != stamp:
                raise ArmError("Motion request interrupted.")
            self.guard()
            self.book.add("preview", plan["summary"], plan)
            self.book.add("start", plan["summary"], plan, self.frame)
            self.analysis.pop("level", None)
            self.levels.clear()
            self.phase = "Executing"
            self.native_running = True
            self.viewer_running = name == "pick_cylinder"
            self.motion = asyncio.create_task(self._run_native(name, args, plan))
        finally:
            self.approving = False
            if not self.native_running:
                self.source = None
                if not self.latched:
                    self.phase = "Idle"
        try:
            return await asyncio.shield(self.motion)
        except asyncio.CancelledError:
            if self.native_running:
                await self.stop("Native tool connection lost.")
            raise

    async def _run_native(self, name, args, plan):
        try:
            self.guard()
            if name == "pick_cylinder":
                result = await self.viewer.pickup(plan["identity"], self.guard)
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
            self.native_running = self.viewer_running = False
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
            if name in {"run_job", "rehome"}:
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
            if name == "pick_cylinder":
                return await self._request_motion(name, args)
            if name == "inspect_camera":
                self.check_camera()
                frame, trial, stamp = self.frame, self.book.trial, self.sighted
                observation = await describe(frame)
                self.book.add(
                    "vision",
                    "Camera description (unverified) · " + observation,
                    image=frame,
                    trial=trial,
                )
                return {
                    "observation": observation,
                    "frame_age_s": round(time.monotonic() - stamp, 1),
                    "verified": False,
                }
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
                return {"message": f"Starting {name}. Wait for completion feedback."}
            if name == "observe":
                return self.observe()
            if name == "report":
                return {"report_id": self.book.report(), "message": "Report saved to the notebook."}
            raise ValueError("Unknown operation.")
        except (ArmError, ValueError) as exc:
            self.book.add("refused", str(exc))
            return {"error": str(exc)}
