"""Phone-camera guided pouring: automatic calibration and preset runs.

The phone sees ArUco tags on the gripper and on each measuring cylinder. Calibration has the arm
make a few small known moves while the phone watches the gripper tag. It fits the camera-to-arm
rotation and scale, then records where a cylinder sits between the open jaws. A run repeats
observe -> compute the error in the arm frame -> one capped, previewed move, until each stage is
within tolerance. Every motion is a simple tool translation, a wrist roll or the gripper.
"""

import asyncio
import json
import math
import time
from pathlib import Path

import numpy as np

from . import tags as tagmod
from .arm import WRIST_ROLL, ArmError

PRESETS = Path(__file__).with_name("presets.json")
PHONE_SECONDS = 1.5
UP = np.array([0.0, 0.0, 1.0])


class Halt(ArmError):
    """Stop the run, hold the arm and tell the operator why."""


def load_presets(path=PRESETS):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    bench = data["bench"]
    bench["tag_size_mm"] = {int(k): float(v) for k, v in bench["tag_size_mm"].items()}
    for p in data["presets"]:
        for key in ("source", "target"):
            if p[key] not in bench["tag_size_mm"] or p[key] == bench["gripper_tag"]:
                raise ValueError(f"Preset {p['id']}: tag {p[key]} needs a size in bench.tag_size_mm.")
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
    ("pour", "Pour"),
    ("return", "Return the source"),
]


class Auto:
    def __init__(self, root: Path, robot_factory, presets_path=PRESETS):
        self.root = root
        self.robot_factory = robot_factory
        self.bench, self.presets = load_presets(presets_path)
        self.phone = Phone()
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

    def _step(self, key, status):
        for s in self.steps:
            if s["id"] == key:
                s["status"] = status

    def state(self):
        return {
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
        out = {"seq": seq, "online": True, "size": [w, h], "tags": [], "readings": {}}
        names = {self.gripper: "Gripper"}
        names |= {c: f"Cylinder {n}" for n, c in enumerate(self.cylinders, 1)}
        for t in found.values():
            item = t.as_json() | {"name": names.get(t.id, f"Tag {t.id}"), "tilt": self.tilt(t)}
            out["tags"].append(item)
        g = found.get(self.gripper)
        if self.cal and g is not None:
            for cid in self.cylinders:
                c = found.get(cid)
                if c is not None:
                    gap = self.cal.arm(c.position) + self.cal.grasp - self.cal.arm(g.position)
                    out["readings"][str(cid)] = {
                        "gap_mm": (gap * 1000).round(1).tolist(),
                        "distance_mm": round(float(np.linalg.norm(gap) * 1000), 1),
                        "depth_mm": round(float(c.position[2] * 1000), 1),
                        "tilt": self.tilt(c),
                    }
        self.view = out
        return out

    async def observe(self, ids, frames=5, timeout=4.0):
        """Median camera position of each tag over fresh frames. Halts on a lost or unsteady tag."""
        ids = list(ids)
        seen, samples = None, {i: [] for i in ids}
        angles = {i: [] for i in ids}
        # Frames from before or during the last move arrive late: use only frames received after
        # the camera delay. The phone bridge adds network latency on top of the capture time.
        fresh_after = time.monotonic() + self.bench["camera_delay_s"]
        end = fresh_after + timeout
        count = 0
        while count < frames:
            if time.monotonic() > end:
                if not self.phone.online:
                    raise Halt("Phone camera stopped. Check the phone, then start again.")
                lost = [i for i in ids if len(samples[i]) < frames // 2 + 1]
                raise Halt(f"Lost sight of {self._names(lost)}. Check the phone view, then start again.")
            if self.phone.online and self.phone.seq != seen and self.phone.time >= fresh_after:
                seen = self.phone.seq
                found = await asyncio.to_thread(self.detect, self.phone.jpeg)
                count += 1
                for i in ids:
                    if i in found:
                        samples[i].append(found[i].position)
                        angles[i].append(found[i].angle)
            await asyncio.sleep(0.03)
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
                raise Halt(
                    f"Readings for {self._names([i])} are jumping ({spread:.0f} mm). "
                    "Hold the phone steady and check the lighting."
                )
            out[i] = tagmod.Tag(i, np.zeros((4, 2)), med, float(np.median(angles[i])))
        return out

    def _names(self, ids):
        def name(i):
            if i == self.gripper:
                return f"the gripper tag ({i})"
            if i in self.cylinders:
                return f"cylinder {self.cylinders.index(i) + 1} (tag {i})"
            return f"tag {i}"

        return ", ".join(name(i) for i in ids)

    async def move(self, target, label):
        """Go to target in straight segments no longer than max_step_mm, each previewed by RUA."""
        cap = self.bench["max_step_mm"] / 1000
        target = np.asarray(target, float)
        for _ in range(100):
            here = (await self.robot.read()).xyz
            gap = target - here
            dist = float(np.linalg.norm(gap))
            if dist < 0.0005:
                return
            await self.robot.move_to(here + (gap if dist <= cap else gap * cap / dist), label)
        raise Halt(f"{label}: too many steps. Check the arm.")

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
        return error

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
            seen = await self.observe(need, frames=8)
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
            await self.robot.grip(b["gripper_open"], "open gripper")
            start = (await self.robot.read()).xyz
            d = b["calibration_move_mm"] / 1000
            offsets = [
                (0, 0, 0),
                (d, 0, 0),
                (-d, 0, 0),
                (0, d, 0),
                (0, -d, 0),
                (0, 0, d),
                (d, d, d),
                (-d, -d, d),
            ]
            cam, arm = [], []
            for n, off in enumerate(offsets, 1):
                self.say(f"Calibration move {n} of {len(offsets)}")
                await self.move(start + np.array(off), f"calibration move {n}")
                pose = await self.robot.read()
                cam.append((await self.observe([self.gripper], frames=6))[self.gripper].position)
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

    def start(self, preset_id):
        if self.cal is None:
            raise ValueError("Calibrate first.")
        if preset_id not in self.presets:
            raise ValueError("Unknown mode.")
        if not self.phone.online:
            raise ValueError("Waiting for the phone camera.")
        self.preset = preset_id
        self._launch("running", self._run(self.presets[preset_id]), RUN_STEPS)

    async def _align(self, label, error, tolerance=None, max_step=None, iterations=24):
        """Repeat: observe, error in the arm frame (m), one capped move. error(obs) -> vector."""
        b = self.bench
        tol = (tolerance or b["align_tolerance_mm"]) / 1000
        cap = (max_step or b["max_step_mm"]) / 1000
        best, stalls = math.inf, 0
        for _ in range(iterations):
            obs = await self._observe_run()
            err = error(obs)
            dist = float(np.linalg.norm(err))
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
            pose = await self.robot.read()
            target = pose.xyz + step
            if np.linalg.norm(target - self._origin) > 0.4:
                raise Halt(f"{label}: the target is more than 40 cm from the start. Check the tags.")
            await self.robot.move_to(target, label)
        raise Halt(f"{label}: not aligned after {iterations} moves. Check the tags and the bench.")

    async def _observe_run(self):
        return await self.observe(self._ids, frames=4)

    async def _run(self, p):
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
            start = await self.robot.read()
            self._origin = start.xyz
            src_home = pos(obs, src)
            grasp_err = pos(obs, src) + cal.grasp - pos(obs, g)
            approach = _unit(_horizontal(start.xyz + grasp_err))  # base -> source, horizontal
            back = approach * b["approach_back_mm"] / 1000
            side = _unit(np.cross(approach, UP)) * p["side_offset_mm"] / 1000
            if p["tilt_deg"] < 0:
                side = -side  # tilting right moves the lip right: start left of the target
            self._step("check", "done")

            # Approach: up, over, down, in.
            self._step("approach", "active")
            await self.robot.grip(b["gripper_open"], "open gripper")
            carry = b["carry_height_mm"] / 1000

            def grasp_point(o):
                return pos(o, src) + cal.grasp

            await self._align("Rise clear", lambda o: _up(grasp_point(o)[2] + carry - pos(o, g)[2]))
            await self._align(
                "Move above the source", lambda o: _horizontal(grasp_point(o) - back - pos(o, g))
            )
            await self._align("Lower to grasp height", lambda o: grasp_point(o) - back - pos(o, g))
            await self._align(
                "Move in to grasp", lambda o: grasp_point(o) - pos(o, g), tolerance=3, max_step=15
            )
            self._step("approach", "done")

            self._step("grasp", "active")
            await self.robot.grip(b["gripper_close"], "close gripper")
            opening = (await self.robot.read()).opening
            if not b["held_min"] <= opening <= b["held_max"]:
                raise Halt(
                    f"No cylinder in the gripper (opening {opening:.2f}). The arm holds. "
                    "Open the gripper in the RUA viewer and check the bench."
                )
            before = await self.observe(self._ids, frames=4)
            lift = b["test_lift_mm"] / 1000
            await self.move((await self.robot.read()).xyz + UP * lift, "test lift")
            after = await self.observe(self._ids, frames=4)
            rose = (pos(after, src) - pos(before, src))[2]
            if rose < 0.6 * lift:
                raise Halt(
                    f"The cylinder rose only {rose * 1000:.0f} mm in a {lift * 1000:.0f} mm test lift. "
                    "It is not held firmly. The arm holds."
                )
            self._step("grasp", "done")

            self._step("carry", "active")
            pour_at = UP * p["pour_height_mm"] / 1000
            await self._align(
                "Lift to carry height", lambda o: _up(pos(o, dst)[2] + carry - pos(o, src)[2])
            )
            await self._align(
                "Carry over the target", lambda o: _horizontal(pos(o, dst) + side - pos(o, src))
            )
            await self._align(
                "Lower to pour height",
                lambda o: pos(o, dst) + side + pour_at - pos(o, src),
                tolerance=3,
                max_step=15,
            )
            self._step("carry", "done")

            self._step("pour", "active")
            upright_roll = (await self.robot.read()).joints[WRIST_ROLL]
            await self.robot.roll_to(upright_roll + math.radians(p["tilt_deg"]), "tilt to pour")
            self.say(f"Pouring for {p['pour_seconds']} s")
            await asyncio.sleep(p["pour_seconds"])
            await self.robot.roll_to(upright_roll, "return upright")
            back_up = await self.observe(self._ids, frames=5)
            t = tagmod.wrap(back_up[src].angle - cal.upright.get(src, back_up[src].angle))
            if abs(t) > b["upright_tolerance_deg"] * 2:
                raise Halt(
                    f"The source cylinder reads {t:+.0f}° after returning upright. The arm holds."
                )
            self._step("pour", "done")

            self._step("return", "active")
            if p.get("return_source", True):
                await self._align("Lift clear", lambda o: _up(pos(o, dst)[2] + carry - pos(o, src)[2]))
                await self._align("Carry back", lambda o: _horizontal(src_home - pos(o, src)))
                await self._align(
                    "Lower onto the bench",
                    lambda o: src_home + UP * 0.003 - pos(o, src),
                    tolerance=3,
                    max_step=15,
                )
                await self.robot.grip(b["gripper_open"], "release")
                pose = await self.robot.read()
                await self.move(pose.xyz - back, "back away")
            self._step("return", "done")
            self.mode = "done"
            self.say(f"{p['name']}: done.")
        finally:
            robot, self.robot = self.robot, None
            if robot is not None:
                await robot.__aexit__(None, None, None)
