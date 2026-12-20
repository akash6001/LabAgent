"""Render the SO-101 joint chain in the robot base frame for a viewer request."""

import asyncio
import itertools
import math
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree

import cv2
import numpy as np

JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll")
MODEL = Path(".tools/rua/robots/so101/robot-soft-gripper-camera.urdf")


async def snapshot(client, state):
    """Omit the optional diagram when the assigned model cannot be matched."""
    try:
        async with asyncio.timeout(0.5):
            if tuple((await client.state()).joint_names) == JOINTS:
                return await asyncio.to_thread(render, state)
    except OSError, ValueError, AttributeError, ElementTree.ParseError, cv2.error:
        return None
    return None


@lru_cache(maxsize=1)
def _origins():
    robot = ElementTree.parse(MODEL)
    transforms = []
    for name in (*JOINTS, "gripper_frame_joint"):
        joint = robot.find(f"./joint[@name='{name}']")
        if name in JOINTS and joint.find("axis").get("xyz") != "0 0 1":
            raise ValueError("Unsupported axis")
        origin = joint.find("origin")
        matrix = np.eye(4)
        matrix[:3, 3] = np.fromstring(origin.get("xyz"), sep=" ") * 1000
        for axis, angle in zip(np.eye(3), map(float, origin.get("rpy").split()), strict=True):
            matrix[:3, :3] = cv2.Rodrigues(axis * angle)[0] @ matrix[:3, :3]
        transforms.append(matrix)
    return transforms


def chain(joints):
    matrix = np.eye(4)
    points = [np.zeros(3)]
    for origin, angle in zip(_origins(), (*joints, 0.0), strict=True):
        matrix = matrix @ origin
        points.append(matrix[:3, 3].copy())
        matrix[:3, :3] = matrix[:3, :3] @ cv2.Rodrigues(np.array([0.0, 0.0, angle]))[0]
    return np.array(points)


def render(state):
    points = chain(state.measured_joints)
    tool = np.array(state.tool.position) * 1000
    if not math.dist(points[-1], tool) < 3:
        return None
    points[-1] = tool
    image = np.full((510, 1000, 3), (32, 26, 22), np.uint8)
    white, teal, orange = (235, 235, 235), (200, 220, 80), (63, 166, 255)

    def label(text, xy, color=white, size=0.55):
        cv2.putText(image, text, xy, cv2.FONT_HERSHEY_SIMPLEX, size, color, 1, cv2.LINE_AA)

    def line(a, b, color, width=1):
        cv2.line(image, a, b, color, width, cv2.LINE_AA)

    label("SO-101    /    3D joint positions", (24, 32), teal, 0.65)
    label("Top view    /    base frame", (525, 32), teal, 0.65)
    line((500, 16), (500, 413), (78, 72, 69))
    for panel, projection in enumerate(
        ([[0.8, -0.6, 0], [-0.3, -0.4, -0.866]], [[1, 0, 0], [0, -1, 0]])
    ):
        basis = np.array(projection)
        flat = points @ basis.T
        scale = min(1.45, 370 / max(1, np.ptp(flat[:, 0])), 300 / max(1, np.ptp(flat[:, 1])))
        center = (flat.min(axis=0) + flat.max(axis=0)) / 2

        def project(p, basis=basis, center=center, scale=scale, panel=panel):
            return tuple(np.rint((basis @ p - center) * scale + [250 + 500 * panel, 226]).astype(int))

        for i in range(-500, 501, 50):
            for a, b in (([i, -500, 0], [i, 500, 0]), ([-500, i, 0], [500, i, 0])):
                ok, u, v = cv2.clipLine((panel * 500 + 10, 50, 480, 355), project(a), project(b))
                if ok:
                    line(u, v, (73, 65, 60) if i == 0 else (47, 40, 36))
        for a, b in itertools.pairwise(points):
            line(project(a), project(b), teal, 6)
        for p in points:
            cv2.circle(image, project(p), 6, white, -1, cv2.LINE_AA)
        cv2.circle(image, project(tool), 9, orange, -1, cv2.LINE_AA)
        label("TCP", project(tool) + np.array([12, -8]), orange)
        for axis, name in zip(np.eye(3)[: 2 if panel else 3], ("+X", "+Y", "+Z"), strict=False):
            cv2.arrowedLine(image, project(points[0]), project(axis * 40), white, 2, cv2.LINE_AA)
            label(name, project(axis * 52))
    label("TCP mm    X {:+.1f}    Y {:+.1f}    Z {:+.1f}".format(*tuple(tool)), (23, 448), orange, 0.65)
    label(
        f"Wrist roll {math.degrees(state.measured_joints[-1]):+.1f} deg    |    Jaw opening {state.gripper_opening:.1%}",
        (540, 448),
    )
    label(
        "50 mm grid   /   Initial pose only   /   Schematic links, no objects or collision geometry",
        (23, 487),
    )
    ok, data = cv2.imencode(".jpg", image)
    return data.tobytes() if ok else None
