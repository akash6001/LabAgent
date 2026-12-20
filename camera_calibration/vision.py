"""Vision for the SO-101 agent: camera pixels -> arm base-frame x, y on the table.

    from vision import Vision
    v = Vision()                       # loads calib_cam.yaml + table_map.yaml, opens camera 0
    for t in v.tags():                 # grabs a frame, finds ArUco DICT_4X4_50 tags
        print(t["id"], t["x"], t["y"], t["angle_deg"])
    x, y = v.pixel_to_arm(640, 360)    # any pixel (raw, distorted image) -> arm x, y
    v.close()

Frame source: by default the USB camera (OpenCV). To use frames that come from
somewhere else (e.g. the robot SDK), pass source=<callable returning a BGR or
gray numpy image>, or call v.tags(frame) / v.pixel_to_arm(u, v) with your own frame.

All x, y are in the unit the table was mapped in (table_map.yaml "unit", mm by default),
on the TABLE PLANE. Points above the table (top of a tall object) map to where the
camera ray hits the table, i.e. further from the camera than the object really is.
"""
from pathlib import Path

import cv2
import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
CALIB = HERE / "calib_cam.yaml"
TABLE_MAP = HERE / "table_map.yaml"
ARUCO_DICT = cv2.aruco.DICT_4X4_50


# ---------- calibration ----------

def load_calib(path=CALIB):
    c = yaml.safe_load(Path(path).read_text())
    i = c["intrinsics"]
    K = np.array([[i["fx"], 0, i["cx"]], [0, i["fy"], i["cy"]], [0, 0, 1]], float)
    return K, np.array(c["distortion"], float), tuple(c["image_size"])


def scale_K(K, calib_size, frame_size):
    """Adapt K if frames arrive at a different resolution with the same aspect ratio."""
    (cw, ch), (fw, fh) = calib_size, frame_size
    if (cw, ch) == (fw, fh):
        return K
    if abs(cw / ch - fw / fh) > 0.01:
        raise ValueError(f"frame {fw}x{fh} has a different shape from the calibration {cw}x{ch}: "
                         f"recalibrate at this resolution")
    K = K.copy()
    K[0] *= fw / cw
    K[1] *= fh / ch
    return K


def undistort(px, K, dist, P):
    """Nx2 raw pixels (frame whose camera matrix is K) -> Nx2 undistorted pixels in the
    CALIBRATION resolution (camera matrix P = calibration K). The table homography lives
    in that space, so it works whatever resolution frames arrive at."""
    p = np.asarray(px, np.float64).reshape(-1, 1, 2)
    return cv2.undistortPoints(p, K, dist, P=P).reshape(-1, 2)


# ---------- ArUco ----------

_detector = None


def detect_aruco(img):
    """-> list of (id, 4x2 corners in raw pixels). Corner order is the marker's TL, TR, BR, BL."""
    global _detector
    if _detector is None:
        params = cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        _detector = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(ARUCO_DICT), params)
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    corners, ids, _ = _detector.detectMarkers(gray)
    if ids is None:
        return []
    return [(int(i), c.reshape(4, 2)) for i, c in zip(ids.ravel(), corners)]


def quad_centre(q):
    """Intersection of the diagonals: the true centre of a flat square under perspective
    (the mean of the 4 corners is not)."""
    p0, p1, p2, p3 = [np.append(q[k], 1.0) for k in range(4)]
    x = np.cross(np.cross(p0, p2), np.cross(p1, p3))
    return x[:2] / x[2] if abs(x[2]) > 1e-12 else q.mean(axis=0)


# ---------- homography ----------

def apply_H(H, pts):
    p = np.asarray(pts, np.float64).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(p, H).reshape(-1, 2)


def fit_homography(px_und, xy):
    """Undistorted pixels -> table x, y. Returns H, per-point fit error, leave-one-out error (or None)."""
    px_und, xy = np.asarray(px_und, float), np.asarray(xy, float)
    n = len(xy)
    if n < 4:
        raise ValueError(f"need at least 4 points, have {n}")
    H, _ = cv2.findHomography(px_und, xy, 0)
    if H is None:
        raise ValueError("homography fit failed (points in a line?)")
    fit_err = np.linalg.norm(apply_H(H, px_und) - xy, axis=1)
    loo = None
    if n >= 5:        # predict each point from a fit without it: honest error
        loo = np.zeros(n)
        for k in range(n):
            m = np.arange(n) != k
            Hk, _ = cv2.findHomography(px_und[m], xy[m], 0)
            loo[k] = np.linalg.norm(apply_H(Hk, px_und[k:k + 1])[0] - xy[k])
    return H, fit_err, loo


# ---------- the agent-facing class ----------

class Vision:
    def __init__(self, calib=CALIB, table_map=TABLE_MAP, source=0, width=None, height=None):
        """source: camera index (int), or a callable returning an image, or None (pass frames yourself)."""
        self.K0, self.dist, self.calib_size = load_calib(calib)
        self.K = self.K0
        self.frame_size = self.calib_size
        self.H = None
        self.unit = "mm"
        if table_map is not None and Path(table_map).is_file():
            m = yaml.safe_load(Path(table_map).read_text())
            self.H = np.array(m["H"], float)
            self.unit = m.get("unit", "mm")
        self._reader = None
        self._grab = None
        if callable(source):
            self._grab = source
        elif source is not None:
            from camera import Reader
            w, h = (width, height) if width else self.calib_size
            self._reader = Reader(int(source), w, h)
            self._reader.start()
            self._seq = 0

    @property
    def mapped(self):
        return self.H is not None

    def _use_frame(self, img):
        size = (img.shape[1], img.shape[0])
        if size != self.frame_size:
            self.K = scale_K(self.K0, self.calib_size, size)
            self.frame_size = size
        return img

    def grab(self):
        """Newest camera frame (BGR)."""
        if self._grab is not None:
            img = self._grab()
            if img is None:
                raise RuntimeError("frame source returned None")
            return self._use_frame(np.asarray(img))
        if self._reader is None:
            raise RuntimeError("Vision has no frame source: pass a frame, or source=<camera index | callable>")
        self._seq, img = self._reader.wait_frame(self._seq)
        return self._use_frame(img)

    def undistort(self, px):
        return undistort(px, self.K, self.dist, self.K0)

    def pixel_to_arm(self, u, v):
        """Raw image pixel -> (x, y) on the table in the arm's base frame."""
        if self.H is None:
            raise RuntimeError("no table_map.yaml: run  python table_map.py record  first")
        x, y = apply_H(self.H, self.undistort([[u, v]]))[0]
        return float(x), float(y)

    def pixels_to_arm(self, px):
        return apply_H(self.H, self.undistort(px))

    def tags(self, frame=None):
        """Detect ArUco DICT_4X4_50 tags. Each: id, x, y (tag centre, arm frame), angle_deg
        (direction of the tag's top edge, left->right, in the arm frame: 0 = +x, 90 = +y),
        u, v (centre pixel), corners_px."""
        img = self.grab() if frame is None else self._use_frame(np.asarray(frame))
        out = []
        for tid, q in detect_aruco(img):
            qu = self.undistort(q)
            c_und = quad_centre(qu)
            # report the raw-pixel centre too (redistort-free: centre of raw quad's diagonals)
            u, v = quad_centre(q)
            t = dict(id=tid, u=float(u), v=float(v), corners_px=q.tolist(), x=None, y=None, angle_deg=None)
            if self.H is not None:
                xy = apply_H(self.H, np.vstack([c_und, qu]))
                c, a = xy[0], xy[1:]
                edge = (a[1] - a[0]) + (a[2] - a[3])          # top + bottom edge, TL->TR direction
                t.update(x=float(c[0]), y=float(c[1]),
                         angle_deg=float(np.degrees(np.arctan2(edge[1], edge[0]))))
            out.append(t)
        return sorted(out, key=lambda t: t["id"])

    def tag(self, tag_id, frame=None):
        """One tag by id, or None if not visible."""
        return next((t for t in self.tags(frame) if t["id"] == tag_id), None)

    def close(self):
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
