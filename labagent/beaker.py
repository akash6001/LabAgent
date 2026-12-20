"""Beaker liquid level and tilt from the phone camera, which sees the beaker from the side.

Ported from rua_web/level.py so the console can show the readings next to the phone view.
Read-only: nothing here moves the arm or changes the motion interlocks.

The operator drags a box over the inside of the beaker on the phone view:
  bottom edge = inner bottom (ml_bottom, normally 0)
  top edge    = a known graduation (ml_top) above the highest level to measure.
The top rows of the box are the air reference. The level is the row where each row's difference
from air steps up (best two-segment fit). Rows map linearly to mL (straight-walled beaker).

Modes:
  plain    colour difference: coloured or cloudy liquid.
  stripes  stage 4: a black-and-white vertically striped card behind the beaker. Liquid
           magnifies and flips the stripes, so clear water stops matching the air rows.

Tilt: with a marker on the beaker (beaker_tag_id, default 5), the box follows the marker and tilt
is the marker's rotation since the box was drawn. Readings beyond max_tilt_deg are flagged.
"""

import asyncio
import csv
import json
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from . import vision

STRIP_W, STRIP_H = 64, 256
REF_FRAC = 0.12
MIN_CONTRAST = 3.0
CONSISTENT_N = 5
MEASURE_SECONDS = 1.5
STAGES = {
    1: "Pick up the beaker",
    2: "Pour",
    3: "Initial and final level",
    4: "Striped background",
}
DEFAULTS = {
    "roi": None,
    "roi_size": None,
    "roi_in_tag": None,
    "ref_tag_angle": 0.0,
    "beaker_tag_id": 5,
    "mode": "plain",
    "ml_bottom": 0.0,
    "ml_top": 100.0,
    "min_contrast": MIN_CONTRAST,
    "smooth_frames": 9,
    "max_tilt_deg": 4.0,
}


def tag_frame(q):
    """2x3 affine from marker coordinates (unit = marker side, origin = centre) to image px."""
    q = np.asarray(q, float)
    ex = ((q[1] - q[0]) + (q[2] - q[3])) / 2
    ey = ((q[3] - q[0]) + (q[2] - q[1])) / 2
    return np.column_stack([ex, ey, q.mean(axis=0)])


def to_tag(a, pts):
    m = np.linalg.inv(np.vstack([a, [0, 0, 1]]))
    p = np.column_stack([np.asarray(pts, float), np.ones(len(pts))])
    return (p @ m.T)[:, :2]


def from_tag(a, pts):
    p = np.column_stack([np.asarray(pts, float), np.ones(len(pts))])
    return p @ a.T


def tag_angle(q):
    q = np.asarray(q, float)
    e = (q[1] - q[0]) + (q[2] - q[3])
    return float(np.degrees(np.arctan2(e[1], e[0])))


def rectify(img, quad):
    dst = np.float32([[0, 0], [STRIP_W - 1, 0], [STRIP_W - 1, STRIP_H - 1], [0, STRIP_H - 1]])
    m = cv2.getPerspectiveTransform(np.float32(quad), dst)
    strip = cv2.warpPerspective(img, m, (STRIP_W, STRIP_H), flags=cv2.INTER_AREA)
    return strip, np.linalg.inv(m)


def row_signal(strip, mode):
    """Per-row difference from the air rows at the top of the strip."""
    nref = max(4, int(STRIP_H * REF_FRAC))
    if mode == "stripes":
        g = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY).astype(np.float32)
        g = cv2.GaussianBlur(g, (3, 1), 0)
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
    """Split d into [air | liquid] where the lower part differs more. Returns (row, contrast)."""
    n = len(d)
    c1, c2 = np.cumsum(d), np.cumsum(d * d)
    best, bk = np.inf, None
    for k in range(max(min_seg, int(n * REF_FRAC)), n - min_seg):
        a_s, b_s = c1[k - 1], c1[-1] - c1[k - 1]
        a_q, b_q = c2[k - 1], c2[-1] - c2[k - 1]
        cost = (a_q - a_s**2 / k) + (b_q - b_s**2 / (n - k))
        if cost < best and b_s / (n - k) > a_s / k:
            best, bk = cost, k
    if bk is None:
        return None, 0.0
    above, below = d[:bk], d[bk:]
    noise = np.sqrt((above.var() * len(above) + below.var() * len(below)) / n)
    noise += 1e-3 * (np.abs(d).mean() + 1e-6)
    return bk, float((below.mean() - above.mean()) / noise)


class Meter:
    def __init__(self, cfg):
        self.cfg = cfg
        self.history = []

    def roi_quad(self, tags, size):
        c = self.cfg
        q = tags.get(c.get("beaker_tag_id"))
        if q is not None and c.get("roi_in_tag"):
            quad = from_tag(tag_frame(q), c["roi_in_tag"])
        else:
            quad = np.array(c["roi"], float) if c.get("roi") else None
            if quad is not None and c.get("roi_size") and tuple(c["roi_size"]) != tuple(size):
                quad = quad * (np.array(size, float) / np.array(c["roi_size"], float))
        tilt = None if q is None else (tag_angle(q) - c.get("ref_tag_angle", 0.0) + 180) % 360 - 180
        return quad, tilt

    def set_roi(self, quad, tags, size):
        c = self.cfg
        quad = np.asarray(quad, float)
        c["roi"], c["roi_size"] = quad.round(2).tolist(), list(size)
        q = tags.get(c.get("beaker_tag_id"))
        if q is not None:
            c["roi_in_tag"] = to_tag(tag_frame(q), quad).round(4).tolist()
            c["ref_tag_angle"] = round(tag_angle(q), 3)
        else:
            c["roi_in_tag"], c["ref_tag_angle"] = None, 0.0
        self.history.clear()

    def measure(self, img, tags):
        c = self.cfg
        quad, tilt = self.roi_quad(tags, (img.shape[1], img.shape[0]))
        out = {
            "ml": None,
            "ml_smooth": None,
            "frac": None,
            "contrast": 0.0,
            "tilt_deg": None if tilt is None else round(tilt, 2),
            "quad": None,
            "line": None,
            "ok": False,
            "note": "Drag a box over the inside of the beaker on the phone view.",
        }
        if quad is None:
            return out
        out["quad"] = quad.round(1).tolist()
        strip, minv = rectify(img, quad)
        k, contrast = step_fit(row_signal(strip, c.get("mode", "plain")))
        out["contrast"] = round(contrast, 2)
        if k is None or contrast < c.get("min_contrast", MIN_CONTRAST):
            out["note"] = "No clear level. Empty, above the box, or clear liquid (try stripes)."
            self.history.clear()
            return out
        frac = 1.0 - k / (STRIP_H - 1)
        lo, hi = c.get("ml_bottom", 0.0), c.get("ml_top", 100.0)
        ml = lo + frac * (hi - lo)
        self.history = (self.history + [ml])[-int(c.get("smooth_frames", 9)) :]
        pts = np.float32([[[0, k], [STRIP_W - 1, k]]])
        line = cv2.perspectiveTransform(pts, minv).reshape(2, 2)
        out.update(
            ml=round(float(ml), 2),
            ml_smooth=round(float(np.median(self.history)), 2),
            frac=round(frac, 4),
            line=line.round(1).tolist(),
            ok=True,
            note="",
        )
        if tilt is not None and abs(tilt) > c.get("max_tilt_deg", 4.0):
            out["ok"] = False
            out["note"] = f"Beaker tilted {tilt:+.0f}°. Level not reliable; measure upright."
        return out


class Beaker:
    """Phone-view level meter, measurements and stage tracker, persisted in root/beaker.json."""

    def __init__(self, root: Path):
        self.root = root
        self.path = root / "beaker.json"
        self.settings = dict(DEFAULTS)
        self.session = {"stage": 1, "trials": {str(k): [] for k in STAGES}, "measurements": []}
        if self.path.is_file():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.settings.update(saved.get("settings", {}))
            self.session.update(saved.get("session", {}))
        self.meter = Meter(self.settings)
        self.seq = None
        self.size = None
        self.tags = {}
        self.reading = None
        self.issue = ""
        self._lock = threading.Lock()

    def save(self):
        self.root.mkdir(parents=True, exist_ok=True)
        data = {"settings": self.settings, "session": self.session}
        self.path.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def analyse(self, jpeg, seq):
        """Read one phone JPEG. Cached per phone sequence number."""
        with self._lock:
            self._analyse(jpeg, seq)

    def _analyse(self, jpeg, seq):
        if seq == self.seq:
            return
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            self.issue = "Unreadable phone frame."
            return
        self.seq, self.size = seq, (img.shape[1], img.shape[0])
        try:
            self.tags = vision._detect(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
            self.issue = ""
        except ValueError as exc:
            self.tags, self.issue = {}, str(exc)
        self.reading = self.meter.measure(img, self.tags)

    def clear(self):
        self.seq = self.size = self.reading = None
        self.tags = {}

    def set_roi(self, quad, size):
        quad = np.asarray(quad, float)
        if quad.shape != (4, 2) or not np.isfinite(quad).all():
            raise ValueError("The beaker box needs four corner points.")
        if self.size is None or tuple(size) != tuple(self.size):
            raise ValueError("Wait for a live phone frame, then draw the box again.")
        w, h = quad.max(axis=0) - quad.min(axis=0)
        if w < 8 or h < 24:
            raise ValueError("Draw a taller box over the inside of the beaker.")
        self.meter.set_roi(quad, self.tags, size)
        self.seq = None
        self.save()

    def configure(self, **fields):
        c = self.settings
        if fields.get("mode") is not None:
            if fields["mode"] not in ("plain", "stripes"):
                raise ValueError("Mode must be plain or stripes.")
            c["mode"] = fields["mode"]
        lo = c["ml_bottom"] if fields.get("ml_bottom") is None else fields["ml_bottom"]
        hi = c["ml_top"] if fields.get("ml_top") is None else fields["ml_top"]
        if not 0 <= lo < hi <= 5000:
            raise ValueError("The top mark must be above the bottom mark.")
        c["ml_bottom"], c["ml_top"] = float(lo), float(hi)
        if "beaker_tag_id" in fields and fields["beaker_tag_id"] != c["beaker_tag_id"]:
            tid = fields["beaker_tag_id"]
            if tid is not None and not 0 <= tid < 50:
                raise ValueError("Marker IDs run from 0 to 49.")
            c["beaker_tag_id"], c["roi_in_tag"] = tid, None
        if fields.get("stage") is not None:
            if fields["stage"] not in STAGES:
                raise ValueError("Unknown stage.")
            self.session["stage"] = fields["stage"]
            if fields["stage"] == 4:
                c["mode"] = "stripes"
        self.meter.history.clear()
        self.seq = None
        self.save()

    def trial(self, ok):
        st = str(self.session["stage"])
        self.session["trials"].setdefault(st, []).append(
            {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": bool(ok)}
        )
        self.save()

    def reset_trials(self):
        self.session["trials"] = {str(k): [] for k in STAGES}
        self.save()

    async def measure(self, kind, frames, actual_ml=None):
        """Median level over MEASURE_SECONDS of fresh phone frames. frames() -> (jpeg, seq) or None."""
        if kind not in ("initial", "final"):
            raise ValueError("Measurement must be initial or final.")
        vals, tilts, note, seen = [], [], "", None
        end = time.monotonic() + MEASURE_SECONDS
        while time.monotonic() < end:
            got = frames()
            if got and got[1] != seen:
                seen = got[1]
                await asyncio.to_thread(self.analyse, *got)
                r = self.reading or {}
                if r.get("ok"):
                    vals.append(r["ml"])
                    if r.get("tilt_deg") is not None:
                        tilts.append(r["tilt_deg"])
                elif r.get("note"):
                    note = r["note"]
            await asyncio.sleep(0.05)
        if seen is None:
            raise ValueError("Waiting for a live phone camera.")
        ml = round(float(np.median(vals)), 2) if vals else None
        spread = round(float(np.ptp(vals)), 2) if vals else None
        row = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stage": self.session["stage"],
            "kind": kind,
            "ml": ml,
            "spread": spread,
            "frames": len(vals),
            "mode": self.settings["mode"],
            "tilt_deg": round(float(np.median(tilts)), 1) if tilts else None,
            "actual_ml": actual_ml,
            "note": "" if ml is not None else note or "No clear level.",
        }
        if spread is not None and spread > 2.0:
            row["note"] = f"Level moved {spread:.1f} mL while measuring. Keep the beaker still."
        self.session["measurements"] = (self.session["measurements"] + [row])[-200:]
        self.save()
        csv_path = self.root / "beaker_measurements.csv"
        new = not csv_path.is_file()
        with csv_path.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)
        return row

    def stages(self):
        out = []
        for k, name in STAGES.items():
            tr = self.session["trials"].get(str(k), [])
            streak = 0
            for t in reversed(tr):
                if not t["ok"]:
                    break
                streak += 1
            out.append(
                {
                    "stage": k,
                    "name": name,
                    "n": len(tr),
                    "ok": sum(t["ok"] for t in tr),
                    "streak": streak,
                    "consistent": streak >= CONSISTENT_N,
                    "recent": [t["ok"] for t in tr[-10:]],
                }
            )
        return out

    def status(self, online):
        meas = self.session["measurements"]
        last = {
            k: next((m for m in reversed(meas) if m["kind"] == k), None) for k in ("initial", "final")
        }
        poured = None
        if (
            last["initial"]
            and last["final"]
            and None not in (last["initial"]["ml"], last["final"]["ml"])
        ):
            poured = round(last["initial"]["ml"] - last["final"]["ml"], 2)
        errs = {}
        for m in meas:
            if m.get("actual_ml") is not None and m.get("ml") is not None:
                errs.setdefault(m["mode"], []).append(abs(m["ml"] - m["actual_ml"]))
        return {
            "online": online,
            "seq": self.seq if online else None,
            "size": self.size if online else None,
            "tags": {str(i): q.round(1).tolist() for i, q in self.tags.items()} if online else {},
            "reading": self.reading if online else None,
            "issue": self.issue if online else "",
            "settings": {k: self.settings[k] for k in ("mode", "ml_bottom", "ml_top", "beaker_tag_id")},
            "has_box": bool(self.settings.get("roi")),
            "stage": self.session["stage"],
            "stages": self.stages(),
            "consistent_n": CONSISTENT_N,
            "measurements": meas[-8:],
            "last": last,
            "poured": poured,
            "accuracy": {
                k: {
                    "n": len(v),
                    "mean_abs": round(float(np.mean(v)), 2),
                    "max_abs": round(float(np.max(v)), 2),
                }
                for k, v in errs.items()
            },
        }
