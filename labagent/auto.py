"""Phone-camera guided pouring: automatic calibration and preset runs.

The phone sees ArUco tags on the gripper and on each measuring cylinder. Calibration has the arm
make a few small known moves while the phone watches the gripper tag. It fits the camera-to-arm
rotation and scale, then records where a cylinder sits between the open jaws. A run repeats
observe -> compute the error in the arm frame -> one capped, previewed move, until each stage is
within tolerance. Every motion is a simple tool translation, a wrist roll or the gripper, sent
through Hebbian RUA's agent tools (robot.py). The pour runs in short bursts until cylinder 2's level,
read by the phone, reaches the target volume.
"""

import asyncio
import json
import math
import time
from pathlib import Path

import numpy as np

from . import level as levelmod
from . import tags as tagmod
from .arm import WRIST_ROLL, ArmError

PRESETS = Path(__file__).with_name("presets.json")
PHONE_SECONDS = 1.5
UP = np.array([0.0, 0.0, 1.0])


def _jsonable(v):
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, np.generic):
        return v.item()
    return str(v)


def tagmod_img(jpeg):
    return tagmod.decode(jpeg, color=True)


class Halt(ArmError):
    """Stop the run, hold the arm and tell the operator why."""


class UnsteadyTag(Halt):
    """A full observation window exceeded the position spread limit."""


def load_presets(path=PRESETS):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    bench = data["bench"]
    bench["tag_size_mm"] = {int(k): float(v) for k, v in bench["tag_size_mm"].items()}
    bench["level"] = {int(k): v for k, v in bench.get("level", {}).items()}
    bench["pour"] = data["pour"]
    for p in data["presets"]:
        for key in ("source", "target"):
            if p[key] not in bench["tag_size_mm"] or p[key] == bench["gripper_tag"]:
                raise ValueError(f"Preset {p['id']}: tag {p[key]} needs a size in bench.tag_size_mm.")
        if p["target"] not in bench["level"]:
            raise ValueError(
                f"Preset {p['id']}: cylinder {p['target']} needs a level box in bench.level."
            )
    return bench, {p["id"]: p for p in data["presets"]}


def _unit(v):
    n = np.linalg.norm(v)
    if n < 1e-9:
        raise Halt("Cannot work out a direction: two tags coincide. Check the view.")
    return v / n


def _up(dz):
    """Rise only: never lower while lifting clear."""
    return np.array([0.0, 0.0, max(0.0, dz)])


def _horizontal(v):
    return np.array([v[0], v[1], 0.0])


class Phone:
    def __init__(self):
        self.jpeg = None
        self.time = 0.0
        self.seq = 0

    def ingest(self, data: bytes):
        if (
            len(data) > 2_097_152
            or not data.startswith(b"\xff\xd8\xff")
            or not data.endswith(b"\xff\xd9")
        ):
            raise ValueError("Expected a phone JPEG up to 2 MiB.")
        tagmod.decode(data)
        self.jpeg, self.time = data, time.monotonic()
        self.seq += 1

    @property
    def online(self):
        return self.jpeg is not None and time.monotonic() - self.time < PHONE_SECONDS

    def status(self):
        age = time.monotonic() - self.time if self.jpeg else None
        return {
            "online": self.online,
            "seq": self.seq,
            "age_ms": None if age is None else int(age * 1000),
        }


class Calibration:
    def __init__(self, data: dict):
        self.data = data
        self.m = np.array(data["camera_to_arm"], float)  # 3x3 = scale * rotation
        self.grasp = np.array(data["grasp_offset_mm"], float) / 1000  # gripper tag - cylinder tag
        self.upright = {int(k): v for k, v in data["upright_deg"].items()}

    def arm(self, p_cam):
        return self.m @ p_cam


CAL_STEPS = [
    ("phone", "Phone camera streaming"),
    ("arm", "Arm enabled and holding"),
    ("tags", "Gripper and both cylinders in view"),
    ("clear", "Space around the gripper clear"),
    ("measure", "Camera matched to the arm"),
    ("grasp", "Grasp position taught"),
]

RUN_STEPS = [
    ("check", "Check the view"),
    ("approach", "Move to the source cylinder"),
    ("grasp", "Grasp and test lift"),
    ("carry", "Carry over the target"),
    ("pour", "Pour to the target volume"),
    ("return", "Put the source back down"),
]


async def calibration_points(robot, origin, radius):
    """Pick seven well-spaced, previewed offsets plus the stationary reference."""
    standard = radius * np.array(
        [[0, 0, 0], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [1, 1, 1], [-1, -1, 1]]
    )
    if all(await robot.reachable(origin + standard[1:])):
        return standard
    radial = np.array([*origin[:2], 0.0])
    radial /= max(np.linalg.norm(radial), 1e-9)
    z = np.array([0.0, 0.0, 1.0])
    axes = [radial, np.array([-radial[1], radial[0], 0.0]), z]
    directions = [*axes, -radial, -axes[1]]
    for axis in axes[:2]:
        for sign in (-1, 1):
            directions.extend([(sign * axis + z) / math.sqrt(2), (sign * axis + 2 * z) / math.sqrt(5)])
    pool = np.array([v * radius * f for f in (1.0, 0.55) for v in directions])
    ok = await robot.reachable(origin + pool)
    options = list(pool[ok])
    points = [np.zeros(3)]
    while options and len(points) < 8:
        distances = [min(np.linalg.norm(p - q) for q in points) for p in options]
        i = int(np.argmax(distances))
        if distances[i] < 0.005:
            break
        points.append(options.pop(i))
    pts = np.array(points)
    if len(pts) < 8 or np.linalg.svd(pts - pts.mean(0), compute_uv=False)[1] < 0.012:
        raise Halt(
            "Too few reachable calibration points. Choose a less extended starting pose and retry."
        )
    ordered = [points.pop(0)]
    while points:
        ordered.append(points.pop(int(np.argmin([np.linalg.norm(p - ordered[-1]) for p in points]))))
    return np.array(ordered)


class Auto:
    def __init__(self, root: Path, robot_factory, presets_path=PRESETS):
        self.root = root
        self.robot_factory = robot_factory
        self.bench, self.presets = load_presets(presets_path)
        self.phone = Phone()
        self.home_path = root / "home.json"
        self.home = json.loads(self.home_path.read_text()) if self.home_path.exists() else None
        self.path = root / "calibration.json"
        self.cal = Calibration(json.loads(self.path.read_text())) if self.path.is_file() else None
        self.task = None
        self.robot = None
        self.mode = "idle"  # idle | calibrating | running | stopped | done | error
        self.message = "Calibrate once, then pick a mode and press Start."
        self.prompt = None
        self._confirm = asyncio.Event()
        self.steps = []
        self.log = []
        self.view = {"seq": None}
        self.preset = None
        self.target_ml = None
        self.pose = None  # last arm reading, for the mini arm view
        self.cyl_arm = {}  # last known cylinder grasp points in the arm frame (mm)
        self.held = None  # the cylinder in the jaws, for the 3D view
        self.sent = []  # instructions sent to RUA in the current or last task
        memory = root / "pour_memory.json"
        self.memory_path = memory
        self.memory = json.loads(memory.read_text()) if memory.is_file() else {}

    # ---------- shared state ----------
    @property
    def gripper(self):
        return self.bench["gripper_tag"]

    @property
    def cylinders(self):
        return sorted(
            {p["source"] for p in self.presets.values()} | {p["target"] for p in self.presets.values()}
        )

    def say(self, text):
        self.message = text
        self.log = (self.log + [{"t": time.strftime("%H:%M:%S"), "text": text}])[-8:]
        self.record("message", text=text)

    def _step(self, key, status):
        for s in self.steps:
            if s["id"] == key:
                s["status"] = status
                self.record("step", step=s["label"], status=status)

    # ---------- run log: one JSON-lines file per Start, in .labagent/runs/ ----------
    def _open_runlog(self, preset, target_ml):
        runs = self.root / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = runs / f"{stamp}_{preset['id']}.jsonl"
        n = 1
        while path.exists():
            n += 1
            path = runs / f"{stamp}_{preset['id']}_{n}.jsonl"
        self.runlog = path.open("w", encoding="utf-8")
        self.runlog_path = path
        self.record(
            "start",
            mode=preset["name"],
            preset=preset["id"],
            target_ml=target_ml,
            calibration=self.cal.data if self.cal else None,
            bench={k: v for k, v in self.bench.items() if k != "level"},
        )

    def record(self, kind, **data):
        f = getattr(self, "runlog", None)
        if f is None or f.closed:
            return
        line = {"t": time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}", "kind": kind}
        f.write(json.dumps(line | data, default=_jsonable) + "\n")
        f.flush()

    def _close_runlog(self, outcome):
        f = getattr(self, "runlog", None)
        if f is None or f.closed:
            return
        self.record("end", outcome=outcome, message=self.message)
        f.close()

    def state(self):
        return {
            "home_mm": None if not self.home else (np.array(self.home["xyz"]) * 1000).round(1).tolist(),
            "mode": self.mode,
            "message": self.message,
            "prompt": self.prompt,
            "steps": self.steps,
            "log": self.log,
            "calibrated": self.cal is not None,
            "calibration": None
            if self.cal is None
            else {
                "when": self.cal.data.get("when"),
                "residual_mm": self.cal.data.get("residual_mm"),
            },
            "presets": [{"id": p["id"], "name": p["name"]} for p in self.presets.values()],
            "preset": self.preset,
            "target_ml": self.target_ml,
            "held": self.held,
            "runlog": None
            if getattr(self, "runlog_path", None) is None
            else str(self.runlog_path.relative_to(self.root.parent)),
            "presets_full": {
                p["id"]: {"target_ml": p["target_ml"], "target": p["target"]}
                for p in self.presets.values()
            },
            "sent": self.sent[-8:],
            "arm": None
            if self.pose is None
            else {
                "tcp_mm": (self.pose.xyz * 1000).round(1).tolist(),
                "roll_deg": round(math.degrees(self.pose.joints[WRIST_ROLL]), 1),
                "opening": round(float(self.pose.opening), 2),
            },
            "phone": self.phone.status(),
            "busy": self.busy,
        }

    @property
    def busy(self):
        return self.task is not None and not self.task.done()

    # ---------- vision ----------
    def detect(self, jpeg):
        return tagmod.detect(
            tagmod.decode(jpeg), self.bench["tag_size_mm"], self.bench["phone_hfov_deg"]
        )

    def tilt(self, tag):
        ref = self.cal.upright.get(tag.id) if self.cal else None
        return None if ref is None else round(tagmod.wrap(tag.angle - ref), 1)

    def view_state(self):
        """Tags in the latest fresh frame, for the overlay and the readings panel."""
        if not self.phone.online:
            return {"seq": None, "online": False}
        if self.view.get("seq") == self.phone.seq:
            return self.view
        jpeg, seq = self.phone.jpeg, self.phone.seq
        h, w = tagmod.decode(jpeg).shape[:2]
        found = self.detect(jpeg)
        out = {"seq": seq, "online": True, "size": [w, h], "tags": [], "readings": {}, "levels": {}}
        out["cylinders_mm"] = self.cyl_arm
        names = {self.gripper: "Gripper"}
        names |= {c: f"Cylinder {n}" for n, c in enumerate(self.cylinders, 1)}
        for t in found.values():
            item = t.as_json() | {"name": names.get(t.id, f"Tag {t.id}"), "tilt": self.tilt(t)}
            out["tags"].append(item)
        img = None
        held = self.presets[self.preset]["source"] if self.mode == "running" and self.preset else None
        for cid in self.cylinders:
            if cid in found and cid in self.bench["level"] and cid != held:
                img = tagmod_img(jpeg) if img is None else img
                lv = self._level(img, found[cid])
                out["levels"][str(cid)] = lv
        g = found.get(self.gripper)
        if self.cal and g is not None:
            for cid in self.cylinders:
                c = found.get(cid)
                if c is not None:
                    gap = self.cal.arm(c.position) + self.cal.grasp - self.cal.arm(g.position)
                    if self.pose is not None:
                        self.cyl_arm[str(cid)] = ((self.pose.xyz + gap) * 1000).round(1).tolist()
                    out["readings"][str(cid)] = {
                        "gap_mm": (gap * 1000).round(1).tolist(),
                        "arm_mm": None
                        if self.pose is None
                        else ((self.pose.xyz + gap) * 1000).round(1).tolist(),
                        "distance_mm": round(float(np.linalg.norm(gap) * 1000), 1),
                        "depth_mm": round(float(c.position[2] * 1000), 1),
                        "tilt": self.tilt(c),
                    }
        self.view = out
        return out

    def _level(self, img, tag):
        lv = levelmod.measure(
            img, tag.corners, self.bench["tag_size_mm"][tag.id], self.bench["level"][tag.id]
        )
        return lv

    async def read_level(self, cid, frames=5, timeout=4.0):
        """Median level (mL) of an upright cylinder over fresh frames. No clear surface reads 0."""
        fresh_after = time.monotonic() + self.bench["camera_delay_s"]
        end, seen, values = fresh_after + timeout, None, []
        while len(values) < frames:
            if time.monotonic() > end:
                raise Halt(
                    f"Cannot read the level in {self._names([cid])}. Check the phone view and lighting."
                )
            if self.phone.online and self.phone.seq != seen and self.phone.time >= fresh_after:
                seen = self.phone.seq
                jpeg = self.phone.jpeg
                found = await asyncio.to_thread(self.detect, jpeg)
                if cid in found:
                    lv = await asyncio.to_thread(self._level, tagmod_img(jpeg), found[cid])
                    values.append(lv["ml"] or 0.0)
            await asyncio.sleep(0.03)
        ml = float(np.median(values))
        self.record("level", cylinder=cid, ml=round(ml, 2), samples=[round(v, 2) for v in values])
        return ml

    async def read(self):
        self.pose = await self.robot.read()
        return self.pose

    async def observe(self, ids, frames=5, timeout=4.0, *, preview=False):
        """Median camera position of each tag over fresh frames. Halts on a lost or unsteady tag."""
        ids = list(ids)
        seen, samples = None, {i: [] for i in ids}
        angles = {i: [] for i in ids}
        # Frames from before or during the last move arrive late: use only frames received after
        # the camera delay. The phone bridge adds network latency on top of the capture time.
        fresh_after = time.monotonic() + self.bench["camera_delay_s"]
        end = fresh_after + timeout
        # Only before the clearance prompt: wait for a full fresh window through
        # brief network gaps. Never extend post-motion observation deadlines.
        if preview:
            end += 8.0
        window = []
        while len(window) < frames:
            now = time.monotonic()
            if now > end:
                if not self.phone.online:
                    raise Halt("Phone feed stalled. Keep the camera page open and check Wi-Fi.")
                raise Halt(
                    f"Slow phone feed: {len(window)}/{frames} fresh frames in {timeout:g} seconds. "
                    "Check Wi-Fi and retry."
                )
            if preview:
                window = [(t, tags) for t, tags in window if now - t <= timeout]
                if not self.phone.online:
                    window.clear()
                self.prompt = {
                    "text": f"Checking markers: {len(window)}/{frames} fresh frames. "
                    + ("Keep the phone still." if self.phone.online else "Waiting for phone video."),
                    "action": None,
                }
            if self.phone.online and self.phone.seq != seen and self.phone.time >= fresh_after:
                seen = self.phone.seq
                stamp = self.phone.time
                found = await asyncio.to_thread(self.detect, self.phone.jpeg)
                window.append((stamp, found))
            await asyncio.sleep(0.03)
        if preview:
            self.prompt = None
        for _, found in window:
            for i in ids:
                if i in found:
                    samples[i].append(found[i].position)
                    angles[i].append(found[i].angle)
        out = {}
        for i in ids:
            if len(samples[i]) < frames // 2 + 1:
                raise Halt(f"Lost sight of {self._names([i])}. Check the phone view, then start again.")
            pts = np.array(samples[i])
            med = np.median(pts, axis=0)
            spread = np.linalg.norm(pts - med, axis=1).max() * 1000
            if self.cal is not None:
                spread *= np.linalg.norm(self.cal.m, 2)
            if spread > self.bench["max_spread_mm"]:
                raise UnsteadyTag(
                    f"Readings for {self._names([i])} are jumping ({spread:.0f} mm). "
                    "Hold the phone steady and check the lighting."
                )
            out[i] = tagmod.Tag(i, np.zeros((4, 2)), med, float(np.median(angles[i])))
        return out

    async def calibration_sample(self, pose):
        """Only re-sample the camera at a stationary point. Never replay a move."""
        for attempt in range(2):
            try:
                tag = (await self.observe([self.gripper], frames=6))[self.gripper]
            except UnsteadyTag as exc:
                if attempt:
                    raise
                self.say(f"{exc} Rechecking at the same position.")
                tag = None
            now = await self.read()
            if (
                np.linalg.norm(now.xyz - pose.xyz) > 0.002
                or max(abs(a - b) for a, b in zip(now.joints, pose.joints, strict=True)) > 0.015
                or abs(now.opening - pose.opening) > 0.015
            ):
                raise Halt("Arm or grip changed during camera sampling. Inspect the arm.")
            if tag is not None:
                return tag.position

    def _names(self, ids):
        def name(i):
            if i == self.gripper:
                return f"the gripper tag ({i})"
            if i in self.cylinders:
                return f"cylinder {self.cylinders.index(i) + 1} (tag {i})"
            return f"tag {i}"

        return ", ".join(name(i) for i in ids)

    async def move(self, target, label, speed=None):
        """Go to target in straight segments no longer than max_step_mm, each previewed by RUA."""
        cap = self.bench["max_step_mm"] / 1000
        target = np.asarray(target, float)
        for _ in range(100):
            here = (await self.read()).xyz
            gap = target - here
            dist = float(np.linalg.norm(gap))
            if dist < 0.0005:
                return
            await self._move_to(here + (gap if dist <= cap else gap * cap / dist), label, speed)
        raise Halt(f"{label}: too many steps. Check the arm.")

    def _sent(self):
        sent = list(getattr(self.robot, "sent", []))
        if sent:
            self.record("rua", command=sent[-1])
        self.sent = sent

    async def _move_to(self, xyz, label, speed=None):
        await self.robot.move_to(xyz, label, speed=speed)
        self._sent()
        self.pose = await self.robot.read()
        self.record("arm", tcp_mm=(self.pose.xyz * 1000).round(1).tolist())

    async def _roll_to(self, radians, label):
        await self.robot.roll_to(radians, label)
        self._sent()

    async def _grip(self, opening, label):
        await self.robot.grip(opening, label)
        self._sent()

    async def _wait(self, text, action="Continue"):
        self.prompt = {"text": text, "action": action}
        self._confirm.clear()
        await self._confirm.wait()
        self.prompt = None

    def confirm(self):
        if not self.prompt or not self.prompt.get("action"):
            raise ValueError("Nothing is waiting for confirmation.")
        self.prompt = None
        self._confirm.set()

    # ---------- task control ----------
    def _launch(self, mode, coro, steps):
        if self.busy:
            raise ValueError("Already running. Press Stop first.")
        self.mode, self.prompt, self.steps = (
            mode,
            None,
            [{"id": k, "label": v, "status": "pending"} for k, v in steps],
        )
        self.task = asyncio.create_task(self._guarded(coro))

    async def _guarded(self, coro):
        try:
            await coro
        except asyncio.CancelledError:
            self.mode = "stopped"  # stop() finishes the log once the brake is confirmed
            raise
        except Halt as exc:
            self.mode = "error"
            self.say(str(exc))
        except ArmError as exc:
            self.mode = "error"
            self.say(f"{exc} The arm holds where it is.")
        except Exception as exc:  # noqa: BLE001
            self.mode = "error"
            self.say(f"Unexpected problem: {type(exc).__name__}. The arm holds where it is.")
        finally:
            self.prompt = None
            for s in self.steps:
                if s["status"] == "active":
                    s["status"] = "failed" if self.mode in ("error", "stopped") else s["status"]
            if self.mode != "stopped":
                self._close_runlog(self.mode)

    async def stop(self):
        robot, task = self.robot, self.task
        if task and not task.done():
            task.cancel()
        error = None
        if robot is not None:
            try:
                await robot.stop()
            except ArmError as exc:
                error = str(exc)
        if task:
            await asyncio.gather(task, return_exceptions=True)
        self.robot = None
        self.mode, self.prompt = "stopped", None
        for s in self.steps:
            if s["status"] == "active":
                s["status"] = "failed"
        self.say(error or "Stopped. The arm holds where it is. Check the bench before starting again.")
        self._close_runlog("stopped")
        return error

    def home_task(self, save):
        if self.busy:
            raise ValueError("Wait for the active task to finish.")
        if not save and (not self.home or self.held is not None):
            raise ValueError("A saved home and empty gripper are required.")
        self.preset = None
        self.sent = []
        self._launch("saving" if save else "homing", self._home_task(save), [])

    async def _home_task(self, save):
        self.say("Reading the stationary arm." if save else "Checking the route home.")
        async with self.robot_factory() as robot:
            self.robot = robot
            try:
                pose = await self.read()
                if save:
                    data = {
                        "identity": robot.identity,
                        "xyz": pose.xyz.tolist(),
                        "orientation": pose.quaternion,
                    }
                    self.root.mkdir(parents=True, exist_ok=True)
                    tmp = self.home_path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(data))
                    tmp.replace(self.home_path)
                    self.home = data
                    self.say("Home saved. No movement requested.")
                else:
                    await self._return_home(pose)
                self.mode = "done"
            finally:
                self.robot = None

    async def _return_home(self, pose):
        if self.robot.identity != self.home["identity"]:
            raise Halt("Home belongs to a different arm. Save a new home.")
        goal = np.asarray(self.home["xyz"], float)
        orientation = self.home["orientation"]

        def check_orientation(current):
            if not abs(math.sumprod(current.quaternion, orientation)) >= math.cos(0.03 / 2):
                raise Halt("Gripper orientation differs from home. No automatic wrist rotation.")

        check_orientation(pose)
        distance = float(np.linalg.norm(goal - pose.xyz))
        if not 0 <= distance <= 0.4:
            raise Halt("Home is outside the 400 mm travel limit.")
        if distance <= 0.002:
            self.say("Already at home.")
            return
        cap = min(25, self.bench["max_step_mm"]) / 1000
        path = np.linspace(pose.xyz, goal, math.ceil(distance / (cap * 0.8)) + 1)[1:]
        if not all(await self.robot.reachable(path)):
            raise Halt("RUA could not verify the route home. No movement sent.")
        await self._wait(
            f"Return {distance * 1000:.0f} mm to home. Confirm the jaws are empty and the entire path is clear. "
            "The gripper opening will stay unchanged.",
            "Path clear, return home",
        )
        previous = pose.xyz
        self.say("Returning home.")
        for point in path:
            current = await self.read()
            check_orientation(current)
            if (
                np.linalg.norm(current.xyz - previous) > 0.005
                or np.linalg.norm(current.xyz - point) > cap
                or abs(current.opening - pose.opening) > 0.03
            ):
                raise Halt("Arm changed during return. Inspect the workspace.")
            await self._move_to(point, "return home", self.bench["slow_speed_rad_s"])
            previous = point
        final = await self.read()
        check_orientation(final)
        if np.linalg.norm(final.xyz - goal) > 0.005:
            raise Halt("Home position was not reached.")
        self.say("At home.")

    # ---------- calibration ----------
    def calibrate(self):
        self.preset = None
        self._launch("calibrating", self._calibrate(), CAL_STEPS)

    async def _calibrate(self):
        b = self.bench
        sources = self.cylinders
        need = [self.gripper, *sources]

        self._step("phone", "active")
        while not self.phone.online:
            self.prompt = {
                "text": "Start the phone camera: run the phone bridge and press Start on the phone. "
                "Stand the phone sideways to the bench and keep it still.",
                "action": None,
            }
            await asyncio.sleep(0.3)
        self.prompt = None
        self._step("phone", "done")

        self._step("arm", "active")
        while True:
            try:
                robot = self.robot_factory()
                self.robot = await robot.__aenter__()
                break
            except ArmError as exc:
                self.prompt = {"text": f"{exc} Retrying…", "action": None}
                await asyncio.sleep(3)
        self.prompt = None
        try:
            self._step("arm", "done")

            self._step("tags", "active")
            while True:
                found = (
                    await asyncio.to_thread(self.detect, self.phone.jpeg) if self.phone.online else {}
                )
                lost = [i for i in need if i not in found]
                if not lost:
                    break
                self.prompt = {
                    "text": f"Make sure the phone can see {self._names(lost)}. Stand the cylinders "
                    "upright on the bench with their tags facing the phone.",
                    "action": None,
                }
                await asyncio.sleep(0.3)
            self.prompt = None
            seen = await self.observe(need, frames=8, preview=True)
            upright = {str(i): round(seen[i].angle, 2) for i in sources}
            self._step("tags", "done")

            self._step("clear", "active")
            await self._wait(
                f"The arm will make small moves (about {b['calibration_move_mm']} mm) around where it is "
                "now. Keep hands clear and check nothing is within 5 cm of the gripper.",
                "Space is clear, start",
            )
            self._step("clear", "done")

            self._step("measure", "active")
            start = (await self.read()).xyz
            self.say("Previewing reachable calibration points.")
            offsets = await calibration_points(
                self.robot, start, min(25, b["calibration_move_mm"]) / 1000
            )
            if np.linalg.norm((await self.read()).xyz - start) > 0.002:
                raise Halt("Arm moved during preview. Check the workspace and retry.")
            await self._grip(b["gripper_open"], "open gripper")
            cam, arm = [], []
            for n, off in enumerate(offsets, 1):
                self.say(f"Calibration move {n} of {len(offsets)}")
                await self.move(start + np.array(off), f"calibration move {n}")
                pose = await self.read()
                cam.append(await self.calibration_sample(pose))
                arm.append(pose.xyz)
            await self.move(start, "back to start")
            s, r, _, rms = tagmod.umeyama(cam, arm)
            moved = np.linalg.norm(np.array(cam) - np.mean(cam, 0), axis=1).max()
            if moved < 1e-3:
                raise Halt("The gripper tag did not move in the phone view. Is tag 16 on the gripper?")
            if rms > 0.004 or not 0.4 < s < 2.5:
                raise Halt(
                    f"Calibration fit is poor ({rms * 1000:.1f} mm). Keep the phone still, "
                    "check tag 16 is flat on the gripper and the measured tag sizes, then recalibrate."
                )
            m = s * r
            self._step("measure", "done")
            self.say(f"Camera matched to the arm within {rms * 1000:.1f} mm.")

            self._step("grasp", "active")
            first = sources[0]
            await self._wait(
                f"Hold the cylinder with tag {first} upright between the open jaws, where they "
                "should close on it. Keep the tag facing the phone. The arm will not move.",
                "Cylinder in place",
            )
            self.prompt = {
                "text": "Keep holding the cylinder between the open jaws… measuring.",
                "action": None,
            }
            got = await self.observe([self.gripper, first], frames=10)
            self.prompt = {
                "text": "Done. Take the cylinder away from the jaws and stand it back.",
                "action": None,
            }
            grasp = m @ (got[self.gripper].position - got[first].position)
            if np.linalg.norm(grasp) > 0.15:
                raise Halt(
                    "The cylinder tag is more than 15 cm from the gripper tag. Teach the grasp again."
                )
            self._step("grasp", "done")

            data = {
                "when": time.strftime("%Y-%m-%d %H:%M"),
                "camera_to_arm": m.round(6).tolist(),
                "residual_mm": round(rms * 1000, 2),
                "grasp_offset_mm": (grasp * 1000).round(2).tolist(),
                "upright_deg": upright,
                "frame_size": list(tagmod.decode(self.phone.jpeg).shape[:2][::-1]),
            }
            self.root.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=1), encoding="utf-8")
            self.cal = Calibration(data)
            self.view = {"seq": None}
            self.mode = "done"
            self.say(
                "Calibration saved. Take the cylinder away from the jaws, then pick a mode and press Start."
            )
        finally:
            robot, self.robot = self.robot, None
            if robot is not None:
                await robot.__aexit__(None, None, None)

    # ---------- runs ----------

    def start(self, preset_id, target_ml=None):
        if self.cal is None:
            raise ValueError("Calibrate first.")
        if preset_id not in self.presets:
            raise ValueError("Unknown mode.")
        if not self.phone.online:
            raise ValueError("Waiting for the phone camera.")
        p = self.presets[preset_id]
        target = p["target_ml"] if target_ml is None else float(target_ml)
        if not 0 < target <= 1000:
            raise ValueError("Set a target volume between 0 and 1000 mL.")
        self.preset, self.target_ml = preset_id, target
        self._launch("running", self._run(p, target), RUN_STEPS)
        self._open_runlog(p, target)

    async def _align(self, label, error, tolerance=None, max_step=None, iterations=24, speed=None):
        """Repeat: observe, error in the arm frame (m), one capped move. error(obs) -> vector."""
        b = self.bench
        tol = (tolerance or b["align_tolerance_mm"]) / 1000
        cap = (max_step or b["max_step_mm"]) / 1000
        best, stalls = math.inf, 0
        frames = 8 if tol < 0.004 else 4  # average more frames for the tight final approaches
        for _ in range(iterations):
            obs = await self.observe(self._ids, frames=frames)
            err = error(obs)
            dist = float(np.linalg.norm(err))
            self.record(
                "align",
                stage=label,
                gap_mm=(err * 1000).round(1).tolist(),
                tags_cam_mm={i: (o.position * 1000).round(1).tolist() for i, o in obs.items()},
            )
            self.say(f"{label}: {dist * 1000:.0f} mm to go")
            if dist <= tol:
                return obs
            if dist > best - 0.0015:
                stalls += 1
                if stalls >= 3:
                    raise Halt(f"{label}: the arm is not getting closer. Check the tags and the bench.")
            else:
                best, stalls = dist, 0
            step = err if dist <= cap else err * (cap / dist)
            pose = await self.read()
            target = pose.xyz + step
            if np.linalg.norm(target - self._origin) > 0.4:
                raise Halt(f"{label}: the target is more than 40 cm from the start. Check the tags.")
            await self._move_to(target, label, speed)
        raise Halt(f"{label}: not aligned after {iterations} moves. Check the tags and the bench.")

    async def _pour(self, p, dst, src, target_ml):
        """Bursts: tilt, hold, tilt back, let the surface settle, read the target. Repeat, shorter
        as the level nears the target. Remembers the overshoot to stop earlier next time."""
        c = self.bench["pour"]
        sign = -1 if p["tilt_direction"] < 0 else 1
        upright = (await self.read()).joints[WRIST_ROLL]
        key = f"{src}->{dst}"
        mem = self.memory.get(key, {})
        rate = mem.get("seconds_per_ml", c["seconds_per_ml"])
        early = max(0.0, mem.get("overshoot_ml", 0.0))
        tilt = abs(c["tilt_start_deg"])
        level = start = await self.read_level(dst)
        tilted_more = False
        try:
            for n in range(1, c["max_bursts"] + 1):
                remaining = target_ml - early - level
                if remaining <= c["tolerance_ml"]:
                    break
                burst = min(c["burst_max_s"], max(c["burst_min_s"], remaining * rate))
                if tilted_more:  # flow at a new angle is unknown: start with a short burst
                    burst, tilted_more = c["burst_min_s"], False
                self.say(
                    f"Pour burst {n}: {level:.1f} → {target_ml:.0f} mL, {burst:.1f} s at {tilt:.0f}°"
                )
                hold = math.radians(tilt * c["hold_fraction"])
                await self._roll_to(upright + sign * math.radians(tilt), f"pour burst {n}")
                await asyncio.sleep(burst)
                await self._roll_to(upright + sign * hold, "stop the flow")
                await asyncio.sleep(c["settle_s"])
                new = await self.read_level(dst)
                poured = new - level
                if poured >= 0.3:
                    rate = 0.5 * rate + 0.5 * (burst / poured)
                # Little or no flow: tilt further, since the source empties as it pours.
                if poured < 0.3 or (poured < 1.5 and target_ml - early - new > 4):
                    if tilt >= abs(c["tilt_max_deg"]) and poured < 0.3:
                        raise Halt(
                            "Nothing more pours at the largest tilt. The source may be empty. The arm holds."
                        )
                    if tilt < abs(c["tilt_max_deg"]):
                        tilt = min(abs(c["tilt_max_deg"]), tilt + c["tilt_step_deg"])
                        tilted_more = True
                level = new
            else:
                raise Halt(f"Not at the target after {c['max_bursts']} bursts. The arm holds.")
        finally:
            await self._roll_to(upright, "return upright")
        final = await self.read_level(dst, frames=7)
        self.say(f"Poured {final - start:.1f} mL; {self._names([dst])} reads {final:.1f} mL.")
        overshoot = final - target_ml
        self.memory[key] = {  # stop a little earlier next time if this run overshot
            "seconds_per_ml": round(rate, 4),
            "overshoot_ml": round(max(0.0, early + 0.5 * overshoot), 2),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        self.memory_path.write_text(json.dumps(self.memory, indent=1), encoding="utf-8")
        self.poured = {"start_ml": start, "final_ml": final, "target_ml": target_ml}

    async def _run(self, p, target_ml):
        b, cal = self.bench, self.cal
        g, src, dst = self.gripper, p["source"], p["target"]
        self._ids = [g, src, dst]
        to_arm = cal.arm

        def pos(obs, i):
            return to_arm(obs[i].position)

        self._step("check", "active")
        obs = await self.observe(self._ids, frames=6)
        for i in (src, dst):
            t = tagmod.wrap(obs[i].angle - cal.upright.get(i, obs[i].angle))
            if abs(t) > b["upright_tolerance_deg"]:
                raise Halt(
                    f"{self._names([i]).capitalize()} is tilted {t:+.0f}°. Stand both cylinders upright."
                )
        self.robot = await self.robot_factory().__aenter__()
        try:
            start = await self.read()
            self._origin = start.xyz
            src_home = pos(obs, src)
            grasp_err = pos(obs, src) + cal.grasp - pos(obs, g)
            approach = _unit(_horizontal(start.xyz + grasp_err))  # base -> source, horizontal
            back = approach * b["approach_back_mm"] / 1000
            side = _unit(np.cross(approach, UP)) * p["side_offset_mm"] / 1000
            if p["tilt_direction"] < 0:
                side = -side  # tilting right moves the lip right: start left of the target
            start_ml = await self.read_level(dst)
            self.say(
                f"{self._names([dst]).capitalize()} reads {start_ml:.0f} mL; target {target_ml:.0f} mL."
            )
            if start_ml >= target_ml - b["pour"]["tolerance_ml"]:
                raise Halt(
                    f"{self._names([dst]).capitalize()} already reads {start_ml:.0f} mL, "
                    f"at or above the {target_ml:.0f} mL target. Nothing to pour."
                )
            self._step("check", "done")

            # Approach: up, over, down, in.
            self._step("approach", "active")
            await self._grip(b["gripper_open"], "open gripper")
            # Both tags sit at the same height on identical cylinders. Pour with the source's base
            # just above the target's rim: source tag above target tag by tag->base + tag->rim.
            pour_height = (b["tag_to_base_mm"] + b["tag_to_rim_mm"] + b["rim_clearance_mm"]) / 1000
            carry = pour_height + b["carry_clearance_mm"] / 1000

            def grasp_point(o):
                return pos(o, src) + cal.grasp

            await self._align("Rise clear", lambda o: _up(grasp_point(o)[2] + carry - pos(o, g)[2]))
            await self._align(
                "Move above the source", lambda o: _horizontal(grasp_point(o) - back - pos(o, g))
            )
            await self._align("Lower to grasp height", lambda o: grasp_point(o) - back - pos(o, g))
            await self._align(
                "Move in to grasp", lambda o: grasp_point(o) - pos(o, g), tolerance=5, max_step=15
            )
            self._step("approach", "done")

            self._step("grasp", "active")
            await self._grip(b["gripper_close"], "close gripper")
            self.held = src
            opening = (await self.read()).opening
            if not b["held_min"] <= opening <= b["held_max"]:
                raise Halt(
                    f"No cylinder in the gripper (opening {opening:.2f}). The arm holds. "
                    "Open the gripper in the RUA viewer and check the bench."
                )
            before = await self.observe(self._ids, frames=4)
            lift = b["test_lift_mm"] / 1000
            await self.move((await self.read()).xyz + UP * lift, "test lift")
            after = await self.observe(self._ids, frames=4)
            rose = (pos(after, src) - pos(before, src))[2]
            if rose < 0.6 * lift:
                raise Halt(
                    f"The cylinder rose only {rose * 1000:.0f} mm in a {lift * 1000:.0f} mm test lift. "
                    "It is not held firmly. The arm holds."
                )
            self._step("grasp", "done")

            self._step("carry", "active")
            pour_at = UP * pour_height
            await self._align(
                "Lift to carry height", lambda o: _up(pos(o, dst)[2] + carry - pos(o, src)[2])
            )
            await self._align(
                "Carry over the target", lambda o: _horizontal(pos(o, dst) + side - pos(o, src))
            )
            await self._align(
                "Lower to pour height",
                lambda o: pos(o, dst) + side + pour_at - pos(o, src),
                tolerance=5,
                max_step=15,
            )
            self._step("carry", "done")

            self._step("pour", "active")
            await self._pour(p, dst, src, target_ml)
            back_up = await self.observe(self._ids, frames=5)
            t = tagmod.wrap(back_up[src].angle - cal.upright.get(src, back_up[src].angle))
            if abs(t) > b["upright_tolerance_deg"] * 2:
                raise Halt(
                    f"The source cylinder reads {t:+.0f}° after returning upright. The arm holds."
                )
            self._step("pour", "done")

            self._step("return", "active")
            # Never just let go: set the source back down on the bench where it was, gently.
            await self._align("Lift clear", lambda o: _up(pos(o, dst)[2] + carry - pos(o, src)[2]))
            await self._align("Carry back", lambda o: _horizontal(src_home - pos(o, src)))
            await self._align(
                "Lower towards the bench",
                lambda o: src_home + UP * 0.02 - pos(o, src),
                max_step=15,
            )
            await self._align(
                "Set it down gently",
                lambda o: src_home + UP * 0.002 - pos(o, src),
                tolerance=5,
                max_step=5,
                speed=b["slow_speed_rad_s"],
            )
            await self._grip(b["gripper_open"], "release on the bench")
            self.held = None
            pose = await self.read()
            await self.move(pose.xyz - back, "back away")
            self._step("return", "done")
            self.mode = "done"
            self.say(f"{p['name']}: done.")
        finally:
            robot, self.robot = self.robot, None
            if robot is not None:
                await robot.__aexit__(None, None, None)
