"""Synthetic end-to-end test (no camera, no arm): python test_synthetic.py

Renders a distorted camera looking at (1) a checkerboard in many poses and (2) a table
with ArUco tags at known arm-frame positions, then checks that calibration, the
table homography and vision.Vision recover the truth. Writes only to a temp folder.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cam_calib as cc  # noqa: E402
import table_map as tm  # noqa: E402
import vision as vz  # noqa: E402

W, H = 1280, 720
K_TRUE = np.array([[900.0, 0, 652.0], [0, 905.0, 355.0], [0, 0, 1]])
D_TRUE = np.array([-0.28, 0.11, 0.0008, -0.0005, -0.02])
rng = np.random.default_rng(1)


def render_plane(tex, mm_per_px, R, t, K=K_TRUE, D=D_TRUE, bg=170):
    """Image of a flat texture lying on the plane z=0 (plane units mm, texture origin = plane origin)."""
    uu, vv = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
    pts = np.stack([uu.ravel(), vv.ravel()], 1).reshape(-1, 1, 2)
    n = cv2.undistortPoints(pts, K, D).reshape(-1, 2)              # normalised rays
    rays = np.hstack([n, np.ones((len(n), 1))])
    # plane z=0 in plane frame: X = R^T (s*ray - t), need X_z = 0
    Rt = R.T
    a = rays @ Rt[2]
    b = Rt[2] @ t
    s = b / a
    X = (rays * s[:, None] - t) @ Rt.T
    mx = (X[:, 0] / mm_per_px).reshape(H, W).astype(np.float32)
    my = (X[:, 1] / mm_per_px).reshape(H, W).astype(np.float32)
    mx[(s <= 0).reshape(H, W)] = -1
    img = cv2.remap(tex, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=bg)
    img = img.astype(np.float32) + rng.normal(0, 2.0, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def pose(rx, ry, rz, t):
    R, _ = cv2.Rodrigues(np.radians([rx, ry, rz]).astype(float))
    return R, np.array(t, float)


def test_calibration(tmp):
    cols, rows, sq = 9, 6, 25.0
    mmpp = 0.5
    sqp = int(sq / mmpp)
    tex = np.full(((rows + 3) * sqp, (cols + 3) * sqp), 255, np.uint8)
    for r in range(rows + 1):
        for c in range(cols + 1):
            if (r + c) % 2 == 0:
                tex[(r + 1) * sqp:(r + 2) * sqp, (c + 1) * sqp:(c + 2) * sqp] = 0
    cc.COLS, cc.ROWS = cols, rows
    shots, descs = [], []
    bw, bh = (cols + 3) * sq, (rows + 3) * sq
    for k in range(60):
        dist = rng.uniform(330, 900)
        rx, ry, rz = rng.uniform(-40, 40), rng.uniform(-40, 40), rng.uniform(-15, 15)
        R, _ = pose(rx, ry, rz, [0, 0, 0])
        # aim the board centre at a random image point
        u, v = rng.uniform(0.15, 0.85) * W, rng.uniform(0.15, 0.85) * H
        ray = np.linalg.inv(K_TRUE) @ [u, v, 1]
        centre = ray / ray[2] * dist
        t = centre - R @ [bw / 2, bh / 2, 0]
        img = render_plane(tex, mmpp, R, t)
        corners = cc.find(img, (cols, rows))
        if corners is None:
            continue
        d = cc.describe(corners, img.shape)
        if cc.is_new(d, descs):
            shots.append(corners); descs.append(d)
        if len(shots) >= 25:
            break
    cv2.imwrite(str(tmp / "sample_board.png"), img)
    print(f"calibration: {len(shots)} synthetic pictures; still need: {cc.todo_list(descs)[1] or 'nothing'}")
    objp = np.zeros((cols * rows, 3), np.float32)
    objp[:, :2] = np.mgrid[0:cols, 0:rows].T.reshape(-1, 2) * (sq / 1000)
    npz = tmp / "calib_cam_shots.npz"
    np.savez(npz, shots=np.array(shots), objp=objp, shape=np.array([H, W]))
    out = tmp / "calib_cam.yaml"
    r = subprocess.run([sys.executable, str(HERE / "cam_calib.py"), "--square", str(sq / 1000), "--load", str(npz),
                        "--out", str(out)], capture_output=True, text=True)
    print(r.stdout[-1500:], r.stderr[-1500:])
    assert r.returncode == 0
    K, D, size = vz.load_calib(out)
    assert size == (W, H)
    for (i, j) in ((0, 0), (1, 1), (0, 2), (1, 2)):
        assert abs(K[i, j] - K_TRUE[i, j]) / K_TRUE[i, j] < 0.01, (i, j, K[i, j], K_TRUE[i, j])
    # distortion: compare effect at the image corner rather than raw coefficients
    c = np.array([[[0.1 * W, 0.1 * H]], [[0.9 * W, 0.9 * H]], [[0.1 * W, 0.9 * H]]])   # inside the covered area
    e = np.abs(cv2.undistortPoints(c, K, D, P=K_TRUE) - cv2.undistortPoints(c, K_TRUE, D_TRUE, P=K_TRUE)).max()
    assert e < 2.0, e
    print(f"  OK: K within 1%, undistortion within {e:.2f} px")
    return out


def table_scene(tags, mmpp=0.5, size_mm=40.0, extent=(-150, 450, -350, 350)):
    """Texture of a table in ARM coordinates (mm): tags = {id: (x, y, angle_deg)}.
    Texture px (c, r) <-> arm (x0 + c*mmpp, y0 + r*mmpp)."""
    x0, x1, y0, y1 = extent
    tex = np.full((int((y1 - y0) / mmpp), int((x1 - x0) / mmpp)), 215, np.uint8)
    d = cv2.aruco.getPredefinedDictionary(vz.ARUCO_DICT)
    sp = int(size_mm / mmpp)
    for tid, (x, y, ang) in tags.items():
        m = cv2.aruco.generateImageMarker(d, tid, sp)
        m = cv2.copyMakeBorder(m, sp // 4, sp // 4, sp // 4, sp // 4, cv2.BORDER_CONSTANT, value=255)
        # marker image axes: +col = marker's top edge left->right; rotate that to `ang` in the arm frame
        s = m.shape[0]
        a = np.radians(ang)
        Rm = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
        cx, cy = (x - x0) / mmpp, (y - y0) / mmpp
        A = np.hstack([Rm, (np.array([cx, cy]) - Rm @ [s / 2, s / 2])[:, None]])
        mask = cv2.warpAffine(np.full_like(m, 255), A, tex.shape[::-1], flags=cv2.INTER_NEAREST)
        warped = cv2.warpAffine(m, A, tex.shape[::-1], flags=cv2.INTER_LINEAR)
        tex[mask > 0] = warped[mask > 0]
    # plane frame for render_plane = texture px * mmpp, origin at texture (0,0) = arm (x0, y0)
    return tex, (x0, y0)


def test_table(tmp, calib):
    mmpp = 0.5
    known = {0: (0, -250, 0), 1: (350, -250, 30), 2: (350, 250, -45), 3: (0, 250, 90),
             4: (175, 0, 10), 5: (100, -100, 170), 6: (280, 120, -120)}
    probe = {10: (220, -180, 60), 11: (60, 150, -30), 12: (300, 0, 135)}
    tex, (x0, y0) = table_scene({**known, **probe}, mmpp)
    # camera ~750 mm from the table, tilted ~25 deg, looking at the middle of the arm's work area.
    # (The texture is seen unmirrored from plane z<0, so the camera sits there.)
    target = np.array([175 - x0, 0 - y0, 0.0])
    C = target + np.array([-320.0, 30.0, -700.0])
    fwd = (target - C) / np.linalg.norm(target - C)
    down = np.array([1.0, 0, 0]) - fwd * fwd[0]          # arm +x points down the image
    down /= np.linalg.norm(down)
    right = np.cross(down, fwd)
    R = np.vstack([right, down, fwd])                     # rows: camera axes in plane coords
    t = -R @ C
    img = render_plane(tex, mmpp, R, t, bg=120)
    cv2.imwrite(str(tmp / "sample_table.png"), img)
    seen = {i for i, _ in vz.detect_aruco(img)}
    print(f"table: tags seen {sorted(seen)}")
    assert set(known) | set(probe) <= seen, seen

    # record step without the window and keyboard: snap from the image, xy from the known table
    class Args:
        image = tmp / "sample_table.png"
        cam = 0
    src = tm.Source(Args, (W, H))
    corners, size = tm.snap_tags(src, show=False)
    tags = [dict(id=i, corners_px=corners[i].tolist(), xy=list(known[i][:2]) if i in known else None)
            for i in sorted(corners)]
    pts = dict(unit="mm", image_size=list(size), tags=tags)
    (tmp / "table_points.yaml").write_text(yaml.safe_dump(pts))
    H_, fit_err, loo = tm.fit_and_save(pts, calib, tmp / "table_map.yaml")
    assert fit_err.max() < 1.0 and np.median(loo) < 2.0, (fit_err, loo)

    v = vz.Vision(calib, tmp / "table_map.yaml", source=lambda: img)
    worst_d, worst_a = 0, 0
    for tg in v.tags():
        if tg["id"] not in probe:
            continue
        x, y, a = probe[tg["id"]]
        dpos = np.hypot(tg["x"] - x, tg["y"] - y)
        da = (tg["angle_deg"] - a + 180) % 360 - 180
        worst_d, worst_a = max(worst_d, dpos), max(worst_a, abs(da))
        print(f"  probe tag {tg['id']}: true ({x},{y},{a:+}d)  got ({tg['x']:.1f},{tg['y']:.1f},{tg['angle_deg']:+.1f}d)"
              f"  err {dpos:.2f} mm, {da:+.2f} deg")
    assert worst_d < 2.0 and worst_a < 2.0, (worst_d, worst_a)
    # pixel_to_arm on a probe tag's centre pixel
    t10 = v.tag(10)
    px = v.pixel_to_arm(t10["u"], t10["v"])
    assert np.hypot(px[0] - 220, px[1] + 180) < 2.0, px
    # without undistortion the same fit is much worse: shows undistortion matters here
    p_raw = np.array([vz.quad_centre(corners[i]) for i in known])
    _, _, loo_raw = vz.fit_homography(p_raw, np.array([known[i][:2] for i in known], float))
    print(f"  OK: probes within {worst_d:.2f} mm / {worst_a:.2f} deg "
          f"(leave-one-out {np.sqrt(np.mean(loo ** 2)):.2f} mm; without undistortion it would be "
          f"{np.sqrt(np.mean(loo_raw ** 2)):.1f} mm)")
    # half-resolution frames: K gets scaled
    small = cv2.resize(img, (W // 2, H // 2), interpolation=cv2.INTER_AREA)
    t10s = v.tag(10, small)
    assert np.hypot(t10s["x"] - 220, t10s["y"] + 180) < 3.0, t10s
    print(f"  OK: half-resolution frame -> tag 10 at ({t10s['x']:.1f}, {t10s['y']:.1f})")


def test_makers(tmp):
    for script, a in (("cam_calib.py", ["--make-board"]), ("table_map.py", ["markers"])):
        r = subprocess.run([sys.executable, str(HERE / script), *a], capture_output=True, text=True, cwd=tmp)
        assert r.returncode == 0, r.stderr
    board = cv2.imread(str(HERE / "checkerboard_9x6_25mm.png"), 0)
    assert cc.find(cv2.resize(board, None, fx=0.3, fy=0.3, interpolation=cv2.INTER_AREA), (9, 6)) is not None
    sheet = cv2.imread(str(HERE / "markers_4x4_50.png"), 0)
    ids = sorted(i for i, _ in vz.detect_aruco(cv2.resize(sheet, None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)))
    assert ids == list(range(8)), ids
    print(f"printables: checkerboard found, marker sheet ids {ids}")


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="so101_vision_test_"))
    test_makers(tmp)
    calib = test_calibration(tmp)
    test_table(tmp, calib)
    print(f"\nALL OK  (sample images in {tmp})")
