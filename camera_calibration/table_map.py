"""Map camera pixels to the SO-101's base frame (x, y on the table) with ArUco tags.

Needs calib_cam.yaml from cam_calib.py. Tags: ArUco DICT_4X4_50, flat on the table.

    python table_map.py markers                 # markers_4x4_50.png: ids 0-7, 40 mm, print at 100%
    python table_map.py record                  # snap the tags, then type the arm x y for each one
    python table_map.py fit                     # refit from table_points.yaml (e.g. after hand edits)
    python table_map.py check                   # live: every tag's arm x, y; click = arm x, y of a pixel

record:
  1. Tape 4+ tags flat, spread over the whole area the arm will work in (6+ is better:
     with 5 or more you get an honest leave-one-out error). Move the arm OUT of the picture.
  2. In the window, press SPACE when all tags are boxed. Their centres are averaged over 15 frames.
  3. For each tag the terminal asks for x y: jog the gripper TIP onto the tag's CENTRE
     (touching the table), read the arm's x, y in the base frame, type them (Enter = skip tag).
  -> table_points.yaml (the raw data) and table_map.yaml (the homography vision.py uses).

Use --image photo.png instead of the camera to work from a saved picture.
"""
import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import yaml

import vision as vz

HERE = Path(__file__).resolve().parent
POINTS = HERE / "table_points.yaml"
GREEN, RED, YELLOW, BLACK = (0, 220, 0), (0, 0, 255), (0, 220, 255), (0, 0, 0)


def to_mm(unit):
    return 1000.0 if unit == "m" else 1.0


def label(img, txt, org, col, fs=0.6):
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_SIMPLEX, fs, BLACK, 4, cv2.LINE_AA)
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_SIMPLEX, fs, col, 1, cv2.LINE_AA)


def make_markers(ids, size_mm, path):
    dpi = 300
    px = int(round(size_mm / 25.4 * dpi))
    w, h = int(210 / 25.4 * dpi), int(297 / 25.4 * dpi)
    gap = int(round(15 / 25.4 * dpi))
    cols = max(1, (w - gap) // (px + gap))
    sheet = np.full((h, w), 255, np.uint8)
    d = cv2.aruco.getPredefinedDictionary(vz.ARUCO_DICT)
    for k, i in enumerate(ids):
        r, c = divmod(k, cols)
        x0, y0 = gap + c * (px + gap), gap + r * (px + gap + 60)
        if y0 + px + 60 > h:
            raise SystemExit("too many markers for one A4 page: use fewer ids or smaller --size-mm")
        sheet[y0:y0 + px, x0:x0 + px] = cv2.aruco.generateImageMarker(d, i, px)
        cv2.putText(sheet, f"id {i}", (x0, y0 + px + 45), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 0, 2)
    cv2.putText(sheet, f"ArUco DICT_4X4_50, {size_mm:g} mm - print at 100%, keep the white border",
                (gap, h - gap), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 0, 2)
    cv2.imwrite(str(path), sheet)
    print(f"wrote {path}: ids {ids[0]}-{ids[-1]}, {size_mm:g} mm. Print at 100%; cut out with a white border.")


class Source:
    """Camera or a still image, same interface."""

    def __init__(self, args, calib_size):
        self.img = None
        self.reader = None
        if args.image:
            self.img = cv2.imread(str(args.image))
            if self.img is None:
                raise SystemExit(f"cannot read {args.image}")
        else:
            from camera import Reader
            self.reader = Reader(args.cam, *calib_size)
            self.reader.start()
            self.seq = 0

    def get(self):
        if self.img is not None:
            return self.img.copy()
        self.seq, f = self.reader.wait_frame(self.seq)
        return f

    def close(self):
        if self.reader:
            self.reader.close()


def snap_tags(src, frames=15, show=True):
    """Live view until SPACE; then average each tag's corners over `frames` frames.
    Returns ({id: 4x2 raw corners}, (w, h))."""
    if show:
        print("Move the arm out of view. SPACE = take the tags, Esc = quit.")
        while True:
            img = src.get()
            view = img.copy()
            dets = vz.detect_aruco(img)
            for tid, q in dets:
                cv2.polylines(view, [q.astype(np.int32)], True, GREEN, 2)
                label(view, f"id{tid}", tuple(q[0].astype(int)), GREEN)
            label(view, f"{len(dets)} tags: {sorted(t for t, _ in dets)}  -  SPACE take, Esc quit", (10, 30), YELLOW)
            cv2.imshow("table_map record", view)
            k = cv2.waitKey(1 if src.img is None else 30) & 0xFF
            if k == 27:
                cv2.destroyAllWindows()
                sys.exit("quit")
            if k == ord(" "):
                break
    acc = {}
    for _ in range(frames):
        img = src.get()
        for tid, q in vz.detect_aruco(img):
            acc.setdefault(tid, []).append(q)
        if src.img is not None:
            break
    cv2.destroyAllWindows()
    need = 1 if src.img is not None else frames // 2      # seen in at least half the frames
    keep = {t: np.mean(qs, axis=0) for t, qs in acc.items() if len(qs) >= need}
    for t, qs in acc.items():
        spread = np.max(np.std(qs, axis=0)) if len(qs) > 1 else 0.0
        if spread > 1.0:
            print(f"  note: tag {t} moved/jittered {spread:.1f} px while averaging")
    return keep, (img.shape[1], img.shape[0])


def ask_xy(tid, unit):
    while True:
        s = input(f"  tag {tid}: jog the tip to its centre, type arm x y ({unit}), Enter = skip: ").strip()
        if not s:
            return None
        try:
            x, y = (float(v) for v in s.replace(",", " ").split()[:2])
            return x, y
        except ValueError:
            print("    type two numbers, e.g.  215.0 -40.5")


def fit_and_save(points, calib_path, out):
    K0, dist, csize = vz.load_calib(calib_path)
    K = vz.scale_K(K0, csize, tuple(points["image_size"]))
    unit = points.get("unit", "mm")
    tags = [t for t in points["tags"] if t.get("xy") is not None]
    if len(tags) < 4:
        raise SystemExit(f"need 4+ tags with arm x, y; have {len(tags)}")
    ids = [t["id"] for t in tags]
    px_und = np.array([vz.quad_centre(vz.undistort(np.array(t["corners_px"]), K, dist, K0)) for t in tags])
    xy = np.array([t["xy"] for t in tags], float)
    H, fit_err, loo = vz.fit_homography(px_und, xy)
    s = to_mm(unit)
    print(f"\nTABLE MAP  ({len(tags)} tags, unit {unit})")
    print("   id        arm x        arm y      fit err  leave-one-out err (mm)")
    for k, t in enumerate(tags):
        print(f"  {t['id']:3d}  {xy[k, 0]:11.2f}  {xy[k, 1]:11.2f}  {fit_err[k] * s:9.2f}"
              + (f"  {loo[k] * s:9.2f}" if loo is not None else ""))
    rms_fit = float(np.sqrt(np.mean(fit_err ** 2)) * s)
    warn = []
    if loo is not None:
        rms_loo = float(np.sqrt(np.mean(loo ** 2)) * s)
        print(f"  error: fit {rms_fit:.2f} mm rms,  leave-one-out {rms_loo:.2f} mm rms (max {loo.max() * s:.2f})"
              f"  <- this is the honest number for a new point")
        print("  (a tag at the edge of the layout has a big leave-one-out error because without it that spot is"
              " outside the others: keep work INSIDE the tags)")
    else:
        rms_loo = None
        warn.append("with exactly 4 tags the fit is exact (0 mm) and says nothing about accuracy: add 2+ more tags")
    worst = int(np.argmax(fit_err))
    if len(tags) >= 5 and fit_err[worst] * s > max(2.0, 4 * np.median(fit_err) * s):
        warn.append(f"tag {ids[worst]} fits much worse than the rest ({fit_err[worst] * s:.1f} mm): "
                    f"check its typed x, y, or re-jog")
    if rms_loo is not None and rms_loo > 5:
        warn.append(f"leave-one-out error {rms_loo:.1f} mm is high: tip not centred, tags not flat, or camera moved")
    span = np.ptp(xy, axis=0) * s
    if min(span) < 100:
        warn.append(f"tags only span {span[0]:.0f} x {span[1]:.0f} mm: spread them over the whole work area")
    for w in warn:
        print("  WARNING: " + w)
    out_d = dict(H=H.tolist(), unit=unit, calibration=Path(calib_path).name, image_size=points["image_size"],
                 tags_used=ids, fit_rms_mm=round(rms_fit, 3),
                 loo_rms_mm=None if rms_loo is None else round(rms_loo, 3),
                 warnings=warn, made=time.strftime("%Y-%m-%d %H:%M"))
    Path(out).write_text(yaml.safe_dump(out_d, sort_keys=False))
    print(f"\nsaved {Path(out).name}.  Check it:  python table_map.py check")
    return H, fit_err, loo


def cmd_record(args):
    K0, dist, csize = vz.load_calib(args.calib)
    src = Source(args, csize)
    try:
        corners, size = snap_tags(src)
    finally:
        src.close()
    if len(corners) < 4:
        raise SystemExit(f"only {len(corners)} tags seen; need 4+")
    print(f"tags seen: {sorted(corners)}")
    old = {}
    if args.points.is_file() and args.reuse:
        old = {t["id"]: t.get("xy") for t in yaml.safe_load(args.points.read_text())["tags"]}
    tags = []
    for tid in sorted(corners):
        xy = old.get(tid) if tid in old and old[tid] is not None else ask_xy(tid, args.unit)
        tags.append(dict(id=tid, corners_px=corners[tid].round(3).tolist(), xy=None if xy is None else list(xy)))
    points = dict(unit=args.unit, image_size=list(size), tags=tags, made=time.strftime("%Y-%m-%d %H:%M"))
    args.points.write_text(yaml.safe_dump(points, sort_keys=False))
    print(f"saved {args.points.name}")
    fit_and_save(points, args.calib, args.out)


def cmd_fit(args):
    fit_and_save(yaml.safe_load(args.points.read_text()), args.calib, args.out)


def draw_check(v, img, truth):
    view = img.copy()
    s = to_mm(v.unit)
    errs = []
    for t in v.tags(img):
        q = np.array(t["corners_px"], np.int32)
        txt = f"id{t['id']} {t['x']:.1f},{t['y']:.1f} {t['angle_deg']:+.0f}d"
        col = GREEN
        if t["id"] in truth:
            e = np.hypot(t["x"] - truth[t["id"]][0], t["y"] - truth[t["id"]][1]) * s
            errs.append(e)
            txt += f" err {e:.1f}mm"
            col = GREEN if e < 5 else YELLOW if e < 10 else RED
        cv2.polylines(view, [q], True, col, 2)
        label(view, txt, (int(q[:, 0].min()), max(20, int(q[:, 1].min()) - 8)), col, 0.55)
    return view, errs


def cmd_check(args):
    v = vz.Vision(args.calib, args.out, source=None)
    if not v.mapped:
        raise SystemExit(f"no {args.out.name}: run  python table_map.py record  first")
    truth = {}
    if args.points.is_file():
        truth = {t["id"]: t["xy"] for t in yaml.safe_load(args.points.read_text())["tags"] if t.get("xy")}
    src = Source(args, v.calib_size)
    click = {}

    def on_mouse(ev, x, y, *_):
        if ev == cv2.EVENT_LBUTTONDOWN:
            click["p"] = (x, y)
            ax, ay = v.pixel_to_arm(x, y)
            click["xy"] = (ax, ay)
            print(f"pixel ({x}, {y}) -> arm x {ax:.2f}  y {ay:.2f} {v.unit}")

    cv2.namedWindow("table_map check")
    cv2.setMouseCallback("table_map check", on_mouse)
    print(f"Tags show arm x, y ({v.unit}) and angle; tags in {args.points.name} also show the error. "
          f"Click anywhere = arm x, y. p = print tags. Esc/q = quit.")
    try:
        while True:
            img = src.get()
            view, errs = draw_check(v, img, truth)
            if "p" in click:
                cv2.drawMarker(view, click["p"], RED, cv2.MARKER_CROSS, 20, 2)
                label(view, f"{click['xy'][0]:.1f}, {click['xy'][1]:.1f}", (click["p"][0] + 10, click["p"][1] - 10), RED)
            hud = ""
            if errs:
                hud = f"known tags: mean err {np.mean(errs):.1f} mm, max {np.max(errs):.1f} mm"
            label(view, hud + "   click = arm x,y   Esc quit", (10, 30), YELLOW)
            cv2.imshow("table_map check", view)
            k = cv2.waitKey(1 if src.img is None else 30) & 0xFF
            if k in (27, ord("q")):
                break
            if k == ord("p"):
                for t in v.tags(img):
                    print(f"  id {t['id']:2d}  x {t['x']:9.2f}  y {t['y']:9.2f}  angle {t['angle_deg']:+7.1f}")
    finally:
        src.close()
        cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["markers", "record", "fit", "check"])
    ap.add_argument("--cam", default="0", help="camera index (python camera.py lists them) or a phone IP-camera URL")
    ap.add_argument("--image", type=Path, default=None, help="use a saved picture instead of the camera")
    ap.add_argument("--calib", type=Path, default=vz.CALIB)
    ap.add_argument("--points", type=Path, default=POINTS)
    ap.add_argument("--out", type=Path, default=vz.TABLE_MAP)
    ap.add_argument("--unit", choices=["mm", "m"], default="mm", help="unit you type the arm x, y in")
    ap.add_argument("--reuse", action="store_true", help="record: keep x, y already in table_points.yaml for the same ids")
    ap.add_argument("--ids", default="0-7", help="markers: ids, e.g. 0-7")
    ap.add_argument("--size-mm", type=float, default=40.0, help="markers: printed size")
    args = ap.parse_args()
    if args.cmd == "markers":
        a, _, b = args.ids.partition("-")
        ids = list(range(int(a), int(b or a) + 1))
        make_markers(ids, args.size_mm, HERE / "markers_4x4_50.png")
        return
    if not args.calib.is_file():
        raise SystemExit(f"no {args.calib.name}: run cam_calib.py first")
    {"record": cmd_record, "fit": cmd_fit, "check": cmd_check}[args.cmd](args)


if __name__ == "__main__":
    main()
