"""Beaker liquid level + tilt from a camera that sees the beaker from the SIDE.

The user draws a box (ROI) over the inside of the beaker on the camera stream:
  - bottom edge of the box = inner bottom of the beaker  (= ml_bottom, normally 0)
  - top edge of the box    = a height whose volume you know (= ml_top, e.g. a graduation mark),
    and ABOVE the highest liquid level you'll measure (the top rows are the "air" reference).
Inside the box, each row is compared with the air rows at the top; the liquid level is the
row where that difference steps up (best two-segment fit). Linear rows -> ml (straight-walled beaker).

Two modes:
  plain    colour difference vs the air rows: works for coloured / cloudy liquid.
  stripes  stage 4: put a black-and-white VERTICALLY striped card behind the beaker. Through
           liquid the stripes are magnified and flipped (the filled beaker is a lens), so the
           stripe pattern stops matching the air rows: works for clear water.

Tilt: if an ArUco tag is stuck on the beaker (beaker_tag_id), the box follows the tag (drawn
once with the tag visible), and tilt = the tag's rotation in the image since the box was drawn.
"""
import cv2
import numpy as np

STRIP_W, STRIP_H = 64, 256        # the ROI is rectified to this upright strip
REF_FRAC = 0.12                   # top 12% of the strip = air reference
MIN_CONTRAST = 3.0                # step / noise below this = "no clear level"


def tag_frame(q):
    """2x3 affine: tag coords (x along top edge, y down, unit = tag width, origin centre) -> image px."""
    q = np.asarray(q, float)
    o = q.mean(axis=0)
    ex = ((q[1] - q[0]) + (q[2] - q[3])) / 2
    ey = ((q[3] - q[0]) + (q[2] - q[1])) / 2
    return np.column_stack([ex, ey, o])


def to_tag(A, pts):
    M = np.linalg.inv(np.vstack([A, [0, 0, 1]]))
    p = np.column_stack([np.asarray(pts, float), np.ones(len(pts))])
    return (p @ M.T)[:, :2]


def from_tag(A, pts):
    p = np.column_stack([np.asarray(pts, float), np.ones(len(pts))])
    return p @ A.T


def tag_angle(q):
    q = np.asarray(q, float)
    e = (q[1] - q[0]) + (q[2] - q[3])
    return float(np.degrees(np.arctan2(e[1], e[0])))


def rectify(img, quad):
    """quad TL, TR, BR, BL (image px) -> upright STRIP_W x STRIP_H strip, and the strip->image matrix."""
    dst = np.float32([[0, 0], [STRIP_W - 1, 0], [STRIP_W - 1, STRIP_H - 1], [0, STRIP_H - 1]])
    M = cv2.getPerspectiveTransform(np.float32(quad), dst)
    strip = cv2.warpPerspective(img, M, (STRIP_W, STRIP_H), flags=cv2.INTER_AREA)
    return strip, np.linalg.inv(M)


def row_signal(strip, mode):
    """Per-row difference from the air rows at the top of the strip (bigger = less like air)."""
    nref = max(4, int(STRIP_H * REF_FRAC))
    if mode == "stripes":
        g = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY).astype(np.float32) if strip.ndim == 3 else strip.astype(np.float32)
        g = cv2.GaussianBlur(g, (3, 1), 0)
        p = g - g.mean(axis=1, keepdims=True)
        p /= np.linalg.norm(p, axis=1, keepdims=True) + 1e-6
        ref = np.median(p[:nref], axis=0)
        ref /= np.linalg.norm(ref) + 1e-6
        best = np.full(STRIP_H, -1.0)
        for s in range(-3, 4):                       # tolerate a few px of sideways shift
            best = np.maximum(best, p @ np.roll(ref, s))
        return 1.0 - best
    lab = cv2.cvtColor(strip, cv2.COLOR_BGR2LAB).astype(np.float32) if strip.ndim == 3 else strip[..., None].astype(np.float32)
    ref = np.median(lab[:nref], axis=0)              # per-column air colour
    return np.abs(lab - ref).sum(axis=2).mean(axis=1)


def step_fit(d, min_seg=6):
    """Best split k of d into [above | below] with the 'below' part differing more.
    Returns (k, contrast) or (None, contrast)."""
    n = len(d)
    c1, c2 = np.cumsum(d), np.cumsum(d * d)
    best, bk = np.inf, None
    for k in range(max(min_seg, int(n * REF_FRAC)), n - min_seg):
        a_n, b_n = k, n - k
        a_s, b_s = c1[k - 1], c1[-1] - c1[k - 1]
        a_q, b_q = c2[k - 1], c2[-1] - c2[k - 1]
        cost = (a_q - a_s ** 2 / a_n) + (b_q - b_s ** 2 / b_n)
        if cost < best and b_s / b_n > a_s / a_n:
            best, bk = cost, k
    if bk is None:
        return None, 0.0
    above, below = d[:bk], d[bk:]
    noise = np.sqrt((above.var() * len(above) + below.var() * len(below)) / n) + 1e-3 * (np.abs(d).mean() + 1e-6)
    return bk, float((below.mean() - above.mean()) / noise)


class LevelMeter:
    def __init__(self, cfg):
        self.cfg = cfg               # dict, shared with the server's settings (see DEFAULTS)
        self.history = []

    def roi_quad(self, tags_px, size=None):
        """Current ROI quad in image px (follows the beaker tag if it was set with the tag), tilt deg.
        size: current frame (w, h); a box drawn at another resolution is rescaled."""
        c = self.cfg
        tid = c.get("beaker_tag_id")
        q = tags_px.get(tid) if tid is not None else None
        if q is not None and c.get("roi_in_tag"):
            quad = from_tag(tag_frame(q), c["roi_in_tag"])
            tilt = tag_angle(q) - c.get("ref_tag_angle", 0.0)
        else:
            quad = np.array(c["roi"], float) if c.get("roi") else None
            if quad is not None and size and c.get("roi_size") and tuple(c["roi_size"]) != tuple(size):
                quad = quad * (np.array(size, float) / np.array(c["roi_size"], float))
            tilt = None if q is None else tag_angle(q) - c.get("ref_tag_angle", 0.0)
        if tilt is not None:
            tilt = (tilt + 180) % 360 - 180
        return quad, tilt

    def set_roi(self, quad, tags_px, size=None):
        """Store a new ROI (4 image points TL, TR, BR, BL); tie it to the beaker tag if visible."""
        c = self.cfg
        c["roi"] = np.asarray(quad, float).round(2).tolist()
        c["roi_size"] = list(size) if size else None
        tid = c.get("beaker_tag_id")
        q = tags_px.get(tid) if tid is not None else None
        if q is not None:
            c["roi_in_tag"] = to_tag(tag_frame(q), quad).round(4).tolist()
            c["ref_tag_angle"] = round(tag_angle(q), 3)
        else:
            c["roi_in_tag"] = None
        self.history.clear()

    def measure(self, img, tags_px):
        """-> dict(ml, ml_smooth, frac, contrast, tilt_deg, quad, line (2 image pts) or None, ok, note)."""
        c = self.cfg
        quad, tilt = self.roi_quad(tags_px, (img.shape[1], img.shape[0]))
        out = dict(ml=None, ml_smooth=None, frac=None, contrast=0.0, tilt_deg=tilt, quad=None, line=None,
                   ok=False, note="draw the beaker box on the camera stream")
        if quad is None:
            return out
        out["quad"] = quad.tolist()
        strip, Minv = rectify(img, quad)
        d = row_signal(strip, c.get("mode", "plain"))
        k, contrast = step_fit(d)
        out["contrast"] = round(contrast, 2)
        if k is None or contrast < c.get("min_contrast", MIN_CONTRAST):
            out["note"] = "no clear level (empty? full above the box? try stripes)"
            self.history.clear()
            return out
        frac = 1.0 - k / (STRIP_H - 1)
        ml = c.get("ml_bottom", 0.0) + frac * (c.get("ml_top", 100.0) - c.get("ml_bottom", 0.0))
        self.history = (self.history + [ml])[-c.get("smooth_frames", 9):]
        line = cv2.perspectiveTransform(np.float32([[[0, k], [STRIP_W - 1, k]]]), Minv).reshape(2, 2)
        out.update(ml=round(float(ml), 2), ml_smooth=round(float(np.median(self.history)), 2), frac=round(frac, 4),
                   line=line.tolist(), ok=True, note="")
        if tilt is not None and abs(tilt) > c.get("max_tilt_deg", 4.0):
            out["ok"] = False
            out["note"] = f"beaker tilted {tilt:+.0f} deg: level not reliable, measure upright"
        return out


DEFAULTS = dict(roi=None, roi_size=None, roi_in_tag=None, ref_tag_angle=0.0, beaker_tag_id=None, mode="plain",
                ml_bottom=0.0, ml_top=100.0, min_contrast=MIN_CONTRAST, smooth_frames=9, max_tilt_deg=4.0)


def draw(view, res, scale=1.0, show_level=True, show_tilt=True, ui=1.0):
    """Draw the ROI, level line + ml, and tilt onto view (view may be resized by `scale`; ui = text size)."""
    f = cv2.FONT_HERSHEY_SIMPLEX
    lw, fs = max(1, round(2 * ui)), 0.6 * ui
    if res.get("quad") is None:
        return
    q = (np.array(res["quad"]) * scale).astype(np.int32)
    if show_level:
        cv2.polylines(view, [q], True, (0, 220, 255), lw, cv2.LINE_AA)
        if res.get("line"):
            a, b = (np.array(res["line"]) * scale).astype(int)
            col = (255, 255, 0) if res["ok"] else (0, 140, 255)
            cv2.line(view, tuple(a), tuple(b), col, lw + 1, cv2.LINE_AA)
            txt = f"{res['ml_smooth']:.1f} ml"
            org = (int(max(a[0], b[0]) + 6), int((a[1] + b[1]) / 2) + 5)
            cv2.putText(view, txt, org, f, fs, (0, 0, 0), lw + 3, cv2.LINE_AA)
            cv2.putText(view, txt, org, f, fs, col, lw, cv2.LINE_AA)
    if show_tilt and res.get("tilt_deg") is not None:
        top = q[:2].mean(axis=0).astype(int)
        t = res["tilt_deg"] + 0.0 if abs(res["tilt_deg"]) >= 0.05 else 0.0
        txt = f"tilt {t:+.1f} deg"
        org = (int(top[0] - 60 * ui), int(top[1] - 10 * ui))
        cv2.putText(view, txt, org, f, fs, (0, 0, 0), lw + 3, cv2.LINE_AA)
        cv2.putText(view, txt, org, f, fs, (255, 120, 255), lw, cv2.LINE_AA)
