"""A simulated bench for tests and a hardware-free demo (LABAGENT_SIM=1).

A fake arm moves instantly to commanded tool positions. A virtual phone beside the bench renders
real ArUco tags (gripper 16, cylinders 18 and 19), so the same detection, calibration and
alignment code runs as on the real bench. A cylinder closed in the jaws moves and tilts with them;
tilted past its spill angle it pours into the other cylinder, whose level the phone reads.
"""

import asyncio
import math

import cv2
import numpy as np

from . import tags as tagmod
from .arm import ArmError
from .robot import Pose, describe

W, H, HFOV = 1280, 720, 66.0
CAMERA = np.array([0.25, -0.46, 0.13])  # side view, looking along +y (base: x forward, y left, z up)
R_CAM = np.column_stack([[1, 0, 0], [0, 0, -1], [0, 1, 0]]).astype(
    float
)  # camera axes in the base frame
GRIP_TAG = np.array([0.0, -0.035, 0.05])  # gripper tag centre relative to the tool point
CYL_TAG = np.array([0.0, -0.016, -0.04])  # cylinder tag relative to its grasp point
CYL_HEIGHT, GRASP_Z = 0.12, 0.06
TAG_SIZE = 0.02
ZERO_Z, ML_PER_MM = 0.035, 0.5  # 0 mL line above the foot
# The simulated cylinders carry their tag low (the real bench has it near the rim), so the sim uses
# its own geometry in place of the bench values from presets.json.
SIM_BENCH = {
    "tag_to_base_mm": 20,
    "tag_to_rim_mm": 100,
    "level": {
        i: {"zero_mm": 15, "top_mm": 95, "half_width_mm": 7, "ml_per_mm": ML_PER_MM} for i in (18, 19)
    },
}


def _rot(axis, angle):
    axis = axis / np.linalg.norm(axis)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * k @ k


class World:
    def __init__(self):
        self.tcp = np.array([0.22, -0.02, 0.15])
        self.roll = 0.0
        self.opening = 0.8
        self.cylinders = {18: np.array([0.16, 0.05, GRASP_Z]), 19: np.array([0.33, 0.05, GRASP_Z])}
        self.tilt = {18: 0.0, 19: 0.0}
        self.held = None  # (id, offset from the tool point)
        self.hidden = set()
        self.teach = False
        self.ml = {18: 40.0, 19: 0.0}

    def flow(self, dt):
        """Pour from a held cylinder tilted past its spill angle into the other one."""
        if not self.held:
            return
        i = self.held[0]
        other = next(c for c in self.ml if c != i)
        spill = 95 - 45 * self.ml[i] / 60
        rate = min(12.0, 0.5 * (abs(math.degrees(self.tilt[i])) - spill))
        if rate > 0 and self.ml[i] > 0:
            v = min(self.ml[i], rate * dt)
            self.ml[i] -= v
            self.ml[other] += v

    def axis(self):
        return np.array([1.0, 0.0, 0.0])  # the jaws point forward; wrist roll turns about it

    def tag_pose(self, i):
        """Tag centre, right and up vectors in the base frame."""
        right, up = np.array([1.0, 0, 0]), np.array([0, 0, 1.0])
        if i == 16:
            r = _rot(self.axis(), self.roll)
            return self.tcp + r @ GRIP_TAG, r @ right, r @ up
        if self.teach and i == 18:
            centre = self.tcp + np.array([0, 0.0, 0])
            return centre + CYL_TAG, right, up
        r = _rot(self.axis(), self.tilt[i])
        return self.cylinders[i] + r @ CYL_TAG, r @ right, r @ up

    def render(self):
        img = np.full((H, W, 3), (214, 218, 222), np.uint8)
        k = tagmod.intrinsics(W, H, HFOV)

        def project(p):
            c = R_CAM.T @ (np.asarray(p) - CAMERA)
            return (k @ (c / c[2]))[:2]

        cv2.rectangle(img, (0, int(project([0.25, 0.05, 0])[1])), (W, H), (186, 178, 168), -1)
        for i, base in self.cylinders.items():
            r = _rot(self.axis(), self.tilt[i])
            foot = base - r @ np.array([0, 0, GRASP_Z])
            pts = [
                foot + r @ np.array([dx, 0, dz])
                for dx, dz in ((-0.016, 0), (0.016, 0), (0.016, CYL_HEIGHT), (-0.016, CYL_HEIGHT))
            ]
            cv2.fillPoly(img, [np.int32([project(p) for p in pts])], (235, 226, 205))
            top = ZERO_Z + self.ml[i] / ML_PER_MM / 1000
            if self.ml[i] > 0.05 and abs(self.tilt[i]) < 0.1:
                liquid = [
                    foot + r @ np.array([dx, 0, dz])
                    for dx, dz in ((-0.015, 0.01), (0.015, 0.01), (0.015, top), (-0.015, top))
                ]
                cv2.fillPoly(img, [np.int32([project(p) for p in liquid])], (196, 120, 52))
        jaw = [
            self.tcp + d
            for d in ((-0.03, 0, -0.02), (0.03, 0, -0.02), (0.03, 0, 0.05), (-0.03, 0, 0.05))
        ]
        cv2.fillPoly(img, [np.int32([project(p) for p in jaw])], (70, 70, 74))
        order = sorted((16, 18, 19), key=lambda i: -np.linalg.norm(self.tag_pose(i)[0] - CAMERA))
        for i in order:  # far to near, so a nearer tag covers a farther one
            size = TAG_SIZE
            if i in self.hidden:
                continue
            centre, right, up = self.tag_pose(i)
            half = size / 2 * 1.25  # quiet zone
            quad = [
                centre + half * (-right + up),
                centre + half * (right + up),
                centre + half * (right - up),
                centre + half * (-right - up),
            ]
            marker = cv2.aruco.generateImageMarker(tagmod.DICTIONARY, i, 160)
            marker = cv2.copyMakeBorder(marker, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
            src = np.float32([[0, 0], [199, 0], [199, 199], [0, 199]])
            m = cv2.getPerspectiveTransform(src, np.float32([project(p) for p in quad]))
            warped = cv2.warpPerspective(marker, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=0)
            mask = cv2.warpPerspective(np.full((200, 200), 255, np.uint8), m, (W, H)) > 128
            img[mask] = warped[mask][:, None]
        return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()


class SimRobot:
    def __init__(self, world: World, delay=0.0):
        self.identity = {"arm": "simulation"}
        self.world = world
        self.delay = delay
        self.moves = []
        self.stopped = False
        self.sent = []

    async def __aenter__(self):
        self.stopped = False
        return self

    async def __aexit__(self, *exc):
        return None

    async def _wait(self):
        if self.stopped:
            raise ArmError("Interrupted. Inspect the arm before any further command.")
        await asyncio.sleep(self.delay)

    async def read(self):
        w = self.world
        return Pose(w.tcp.copy(), [0, 0, 0, 1], [0, 0, 0, 0, w.roll], w.opening)

    async def reachable(self, targets):
        return [p[2] >= 0.01 and np.linalg.norm(p[:2]) <= 0.45 for p in targets]

    async def move_to(self, xyz, label="move", speed=None):
        await self._wait()
        w = self.world
        xyz = np.asarray(xyz, float)
        self.sent.append(f"{describe(xyz - w.tcp)} ({label})")
        if xyz[2] < 0.01 or np.linalg.norm(xyz[:2]) > 0.45:
            raise ArmError("RUA refused the move (outside reach). No move sent.")
        self.moves.append((label, w.tcp.copy(), xyz.copy()))
        w.tcp = xyz
        if w.held:
            i, offset = w.held
            w.cylinders[i] = w.tcp + offset

    async def roll_to(self, radians, label="wrist roll"):
        await self._wait()
        w = self.world
        turn = math.degrees(radians - w.roll)
        self.sent.append(f"Tilt gripper {abs(turn):.0f}° {'right' if turn < 0 else 'left'} ({label})")
        w.roll = radians
        if w.held:
            w.tilt[w.held[0]] = radians

    async def grip(self, opening, label="gripper"):
        await self._wait()
        self.sent.append(f"Set gripper opening {opening:.2f} ({label})")
        w = self.world
        if opening < 0.3:
            near = [i for i, c in w.cylinders.items() if np.linalg.norm(c - w.tcp) < 0.008]
            if near:
                w.held = (near[0], w.cylinders[near[0]] - w.tcp)
                w.opening = 0.22
            else:
                w.opening = opening
        else:
            if w.held:
                i = w.held[0]
                w.cylinders[i] = w.cylinders[i] - np.array([0, 0, w.cylinders[i][2] - GRASP_Z])
            w.held, w.opening = None, opening

    async def stop(self):
        self.stopped = True


async def feed(auto, world, fps=10):
    """Render the virtual phone into the app, placing the cylinder in the jaws when taught."""
    while True:
        world.teach = bool(auto.prompt and "between the open jaws" in auto.prompt["text"])
        world.flow(1 / fps)
        auto.phone.ingest(await asyncio.to_thread(world.render))
        await asyncio.sleep(1 / fps)
