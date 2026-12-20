"""Synthetic tests for level.py:      python rua_web/test_level.py
Demo video for the UI (no hardware):  python rua_web/test_level.py --demo demo.mp4 [--stripes]"""
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import level as lv  # noqa: E402

W, H = 960, 720
X0, X1, YB = 420, 540, 600          # beaker inner walls and inner bottom (px)
YTOP_ROI = 220                      # box top (= ml_top)
rng = np.random.default_rng(0)


def scene(level_y, liquid="blue", background="plain", tag_id=None):
    if background == "stripes":
        bg = np.where((np.arange(W) // 10) % 2 == 0, 30, 225).astype(np.uint8)
        img = np.repeat(np.repeat(bg[None, :, None], H, 0), 3, 2).copy()
    else:
        img = np.full((H, W, 3), (200, 205, 210), np.uint8)
    c = (X0 + X1) / 2
    if liquid and level_y < YB:
        ys = slice(int(level_y), YB)
        if background == "stripes":     # the filled beaker acts as a lens: flip + magnify
            xs = np.arange(X0, X1)
            src = np.clip((c - (xs - c) / 1.6).round().astype(int), 0, W - 1)
            img[ys, X0:X1] = img[ys][:, src]
        if liquid == "blue":
            img[ys, X0:X1] = (img[ys, X0:X1] * np.array([0.9, 0.55, 0.35])).astype(np.uint8)
        elif liquid == "clear":
            img[ys, X0:X1] = np.clip(img[ys, X0:X1].astype(int) - 3, 0, 255).astype(np.uint8)
        img[int(level_y):int(level_y) + 2, X0:X1] = (img[int(level_y):int(level_y) + 2, X0:X1] * 0.7).astype(np.uint8)
    cv2.rectangle(img, (X0 - 4, 120), (X1 + 4, YB + 4), (150, 150, 150), 2)     # glass
    if tag_id is not None:
        d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        m = cv2.aruco.generateImageMarker(d, tag_id, 60)
        m = cv2.copyMakeBorder(m, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)
        img[130:210, 440:520] = m[..., None]
    img = img.astype(np.float32) + rng.normal(0, 3, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


ROI = [[X0 + 8, YTOP_ROI], [X1 - 8, YTOP_ROI], [X1 - 8, YB], [X0 + 8, YB]]


def ml_of(y):        # truth: box bottom 0 ml, box top 100 ml
    return 100.0 * (YB - y) / (YB - YTOP_ROI)


def tags_px(img):      # same detector as the app (vision.detect_aruco, sub-pixel corners)
    for d in (HERE.parent / "camera_calibration", HERE.parent):
        if (d / "vision.py").is_file():
            sys.path.insert(0, str(d))
            break
    import vision
    return dict(vision.detect_aruco(img))


def run(mode, liquid, background, levels=(560, 480, 400, 330, 270)):
    cfg = dict(lv.DEFAULTS, mode=mode)
    m = lv.LevelMeter(cfg)
    m.set_roi(ROI, {})
    errs = []
    for y in levels:
        m.history.clear()
        r = m.measure(scene(y, liquid, background), {})
        e = None if r["ml"] is None else r["ml"] - ml_of(y)
        errs.append(e)
    return errs


def check(name, errs, tol):
    ok = all(e is not None and abs(e) <= tol for e in errs)
    print(f"  {'OK ' if ok else 'BAD'} {name}: errors (ml, of 100) {[None if e is None else round(e, 2) for e in errs]}")
    return ok


def make_demo(path, background="plain", seconds=12, fps=15):
    """Demo video for the web UI without hardware: the beaker (tag 7) drains, tilts, comes back."""
    liquid = "clear" if background == "stripes" else "blue"
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (W, H))
    n = seconds * fps
    for i in range(n):
        ph = i / n
        y = 300 + 220 * min(1.0, max(0.0, (ph - 0.15) / 0.5))          # level drops 300 -> 520
        img = scene(y, liquid, background, tag_id=7)
        ang = 18 * np.sin(np.pi * min(1, max(0, (ph - 0.7) / 0.25)))   # a tilt near the end
        if ang:
            A = cv2.getRotationMatrix2D((480, 400), ang, 1.0)
            img = cv2.warpAffine(img, A, (W, H), borderValue=(200, 205, 210))
        vw.write(img)
    vw.release()
    print(f"wrote {path}: {seconds}s; beaker box: x {X0 + 8}-{X1 - 8}, y {YTOP_ROI}-{YB} px of {W}x{H}")


if __name__ == "__main__":
    if "--demo" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--demo") + 1])
        make_demo(out, "stripes" if "--stripes" in sys.argv else "plain")
        sys.exit(0)
    good = True
    good &= check("plain mode, blue liquid", run("plain", "blue", "plain"), 1.5)
    good &= check("stripes mode, CLEAR water, striped background", run("stripes", "clear", "stripes"), 1.5)
    # plain mode on clear water should NOT give confident wrong answers
    cfg = dict(lv.DEFAULTS, mode="plain")
    m = lv.LevelMeter(cfg); m.set_roi(ROI, {})
    r = m.measure(scene(400, "clear", "plain"), {})
    print(f"  info: plain mode, clear water, plain background -> ml {r['ml']} (truth {ml_of(400):.1f}), "
          f"contrast {r['contrast']}  ({r['note'] or 'found'})  <- why stage 4 exists")
    # empty beaker: no level
    r = m.measure(scene(YB, None, "plain"), {})
    print(f"  {'OK ' if r['ml'] is None else 'BAD'} empty beaker -> {r['ml']} ({r['note']})")
    good &= r["ml"] is None

    # tag-relative box: draw with the tag visible, then rotate + move the whole beaker
    img0 = scene(400, "blue", "plain", tag_id=7)
    cfg = dict(lv.DEFAULTS, beaker_tag_id=7)
    m = lv.LevelMeter(cfg)
    t0 = tags_px(img0)
    assert 7 in t0
    m.set_roi(ROI, t0)
    r0 = m.measure(img0, t0)
    good &= check("tag-tied box, upright", [r0["ml"] - ml_of(400)], 1.5)
    print(f"      tilt upright: {r0['tilt_deg']:+.2f} deg")
    good &= abs(r0["tilt_deg"]) < 1
    for ang in (12.0, -25.0):
        A = cv2.getRotationMatrix2D((480, 400), ang, 1.0)
        A[:, 2] += (60, -30)
        img = cv2.warpAffine(img0, A, (W, H), borderValue=(200, 205, 210))
        t = tags_px(img)
        m.history.clear()
        r = m.measure(img, t)
        # cv2 rotates counter-clockwise for +ang (in the image, y down) -> tag angle -ang
        terr = r["tilt_deg"] - (-ang)
        quad_true = cv2.transform(np.float32([ROI]), A).reshape(4, 2)
        qerr = np.abs(np.array(r["quad"]) - quad_true).max()
        ok = abs(terr) < 1.0 and qerr < 4 and r["ml"] is not None and abs(r["ml"] - ml_of(400)) < 2 and not r["ok"]
        print(f"  {'OK ' if ok else 'BAD'} rotated {ang:+.0f} deg: tilt {r['tilt_deg']:+.2f}, box off by {qerr:.1f} px, "
              f"ml {r['ml']} (flagged: {r['note']})")
        good &= ok
    print("ALL OK" if good else "FAILED")
    sys.exit(0 if good else 1)
