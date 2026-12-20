"""ArUco tags in phone frames: pixel corners, 3D position in the camera frame, and image tilt.

The phone is uncalibrated. A pinhole model from the frame size and an assumed field of view is
enough here: the automatic calibration fits a scale that absorbs the focal-length error, and every
motion is computed from differences between tags seen in the same frame.
"""

import math
from dataclasses import dataclass

import cv2
import numpy as np

DICTIONARY = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)


def _detector():
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    return cv2.aruco.ArucoDetector(DICTIONARY, params)


_DETECTOR = _detector()


@dataclass
class Tag:
    id: int
    corners: np.ndarray  # 4x2 px: TL, TR, BR, BL
    position: np.ndarray  # tag centre in the camera frame, metres (x right, y down, z forward)
    angle: float  # in-image angle of the tag's top edge, degrees (clockwise positive)

    def as_json(self):
        return {
            "id": self.id,
            "corners": self.corners.round(1).tolist(),
            "camera_mm": (self.position * 1000).round(1).tolist(),
            "angle": round(self.angle, 2),
        }


def intrinsics(width, height, hfov_deg):
    f = (width / 2) / math.tan(math.radians(hfov_deg) / 2)
    return np.array([[f, 0, width / 2], [0, f, height / 2], [0, 0, 1]], float)


def decode(jpeg: bytes, color=False):
    flag = cv2.IMREAD_COLOR if color else cv2.IMREAD_GRAYSCALE
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), flag)
    if img is None:
        raise ValueError("Unreadable phone frame.")
    return img


def detect(gray, sizes_mm: dict[int, float], hfov_deg: float) -> dict[int, Tag]:
    """Tags with a known size. Duplicate IDs are dropped: the reading would be ambiguous."""
    corners, ids, _ = _DETECTOR.detectMarkers(gray)
    found: dict[int, Tag] = {}
    if ids is None:
        return found
    h, w = gray.shape[:2]
    k = intrinsics(w, h, hfov_deg)
    seen = ids.flatten().tolist()
    for i, quad in zip(seen, corners):
        if i not in sizes_mm or seen.count(i) > 1:
            continue
        q = quad.reshape(4, 2).astype(np.float64)
        s = sizes_mm[i] / 2000
        obj = np.array([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]], np.float64)
        ok, _, tvec = cv2.solvePnP(obj, q, k, None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        if not ok:
            continue
        edge = (q[1] - q[0]) + (q[2] - q[3])
        found[i] = Tag(i, q, tvec.reshape(3), math.degrees(math.atan2(edge[1], edge[0])))
    return found


def umeyama(src, dst):
    """Similarity transform dst ≈ s R src + t (least squares). Returns s, R, t, rms residual."""
    src, dst = np.asarray(src, float), np.asarray(dst, float)
    mu_s, mu_d = src.mean(0), dst.mean(0)
    a, b = src - mu_s, dst - mu_d
    u, d, vt = np.linalg.svd(b.T @ a / len(src))
    e = np.eye(3)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        e[2, 2] = -1
    r = u @ e @ vt
    s = np.trace(np.diag(d) @ e) / (a**2).sum(1).mean()
    t = mu_d - s * r @ mu_s
    rms = float(np.sqrt((((s * (r @ src.T)).T + t - dst) ** 2).sum(1).mean()))
    return float(s), r, t, rms


def wrap(deg):
    return (deg + 180) % 360 - 180


def sheet(ids, sizes_mm) -> str:
    """Printable A4 SVG: print at 100% and check one black square with a ruler."""
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">',
        '<rect width="210" height="297" fill="#fff"/>',
        (
            '<text x="15" y="18" font-family="sans-serif" font-size="5">LabAgent tags · DICT_4X4_50 · '
            "print at 100% (no scaling) · measure the black square</text>"
        ),
    ]
    x, y = 15, 30
    for i in ids:
        size = sizes_mm[i]
        cell = size / 6
        grid = cv2.aruco.generateImageMarker(DICTIONARY, i, 6)
        parts.append(f'<g transform="translate({x} {y})">')
        for r in range(6):
            for c in range(6):
                if grid[r, c] < 128:
                    parts.append(
                        f'<rect x="{c * cell:.3f}" y="{r * cell:.3f}" width="{cell:.3f}" '
                        f'height="{cell:.3f}" fill="#000"/>'
                    )
        label = {ids[0]: "gripper"}.get(i, "cylinder")
        parts.append(
            f'<text x="0" y="{size + 7}" font-family="sans-serif" font-size="4.5">'
            f"ID {i} · {label} · {size:g} mm</text></g>"
        )
        x += size + 25
        if x + size > 200:
            x, y = 15, y + size + 25
    parts.append("</svg>")
    return "".join(parts)
