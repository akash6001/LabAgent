"""Liquid level in an upright measuring cylinder, read from the side by the phone.

The level box hangs off the cylinder's own ArUco tag, so it follows the cylinder in the image.
Its size is in millimetres on the cylinder (bench.level in presets.json), measured upward from the
tag centre (negative = below the tag): from zero_mm (the 0 mL line) to top_mm, half_width_mm either
side. Inside the box each row is
compared with the air rows at the top; the liquid surface is where that difference steps up.
Rows convert to mL with ml_per_mm. Same method as rua_web/level.py, tied to the tag.
"""

import cv2
import numpy as np

STRIP_W, STRIP_H = 48, 240
REF_FRAC = 0.12
MIN_CONTRAST = 3.0


def tag_frame(corners):
    """2x3 affine from tag units (x along the top edge, y down, unit = tag width) to image px."""
    q = np.asarray(corners, float)
    ex = ((q[1] - q[0]) + (q[2] - q[3])) / 2
    ey = ((q[3] - q[0]) + (q[2] - q[1])) / 2
    return np.column_stack([ex, ey, q.mean(axis=0)])


def box(corners, size_mm, spec):
    """Level box quad (TL, TR, BR, BL) in image px."""
    a = tag_frame(corners)
    w, top, bottom = (
        spec["half_width_mm"] / size_mm,
        spec["top_mm"] / size_mm,
        spec["zero_mm"] / size_mm,
    )
    pts = np.array([[-w, -top, 1], [w, -top, 1], [w, -bottom, 1], [-w, -bottom, 1]])
    return pts @ a.T


def row_signal(strip, mode="plain"):
    nref = max(4, int(STRIP_H * REF_FRAC))
    if mode == "stripes":  # clear water in front of a vertically striped card
        g = cv2.GaussianBlur(cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY).astype(np.float32), (3, 1), 0)
        p = g - g.mean(axis=1, keepdims=True)
        p /= np.linalg.norm(p, axis=1, keepdims=True) + 1e-6
        ref = np.median(p[:nref], axis=0)
        ref /= np.linalg.norm(ref) + 1e-6
        best = np.full(STRIP_H, -1.0)
        for s in range(-3, 4):
            best = np.maximum(best, p @ np.roll(ref, s))
        return 1.0 - best
    lab = cv2.cvtColor(strip, cv2.COLOR_BGR2LAB).astype(np.float32)
    ref = np.median(lab[:nref], axis=0)
    return np.abs(lab - ref).sum(axis=2).mean(axis=1)


def step_fit(d, min_seg=6):
    n = len(d)
    c1, c2 = np.cumsum(d), np.cumsum(d * d)
    best, bk = np.inf, None
    for k in range(max(min_seg, int(n * REF_FRAC)), n - min_seg):
        a_s, b_s = c1[k - 1], c1[-1] - c1[k - 1]
        cost = (c2[k - 1] - a_s**2 / k) + (c2[-1] - c2[k - 1] - b_s**2 / (n - k))
        if cost < best and b_s / (n - k) > a_s / k:
            best, bk = cost, k
    if bk is None:
        return None, 0.0
    above, below = d[:bk], d[bk:]
    noise = np.sqrt((above.var() * len(above) + below.var() * len(below)) / n)
    noise += 1e-3 * (np.abs(d).mean() + 1e-6)
    return bk, float((below.mean() - above.mean()) / noise)


def measure(img, corners, size_mm, spec):
    """-> dict(ml or None, quad, line, contrast). None ml: no clear surface (empty or unclear)."""
    quad = box(corners, size_mm, spec)
    dst = np.float32([[0, 0], [STRIP_W - 1, 0], [STRIP_W - 1, STRIP_H - 1], [0, STRIP_H - 1]])
    m = cv2.getPerspectiveTransform(np.float32(quad), dst)
    strip = cv2.warpPerspective(img, m, (STRIP_W, STRIP_H), flags=cv2.INTER_AREA)
    k, contrast = step_fit(row_signal(strip, spec.get("mode", "plain")))
    out = {"ml": None, "quad": quad.round(1).tolist(), "line": None, "contrast": round(contrast, 1)}
    if k is None or contrast < spec.get("min_contrast", MIN_CONTRAST):
        return out
    height_mm = (1.0 - k / (STRIP_H - 1)) * (spec["top_mm"] - spec["zero_mm"])
    line = cv2.perspectiveTransform(np.float32([[[0, k], [STRIP_W - 1, k]]]), np.linalg.inv(m))
    out["ml"] = round(float(height_mm * spec["ml_per_mm"]), 1)
    out["line"] = line.reshape(2, 2).round(1).tolist()
    return out
