"""Camera reader (OpenCV VideoCapture). Replaces the reference's XIAO serial Reader.

Sources: a camera index (laptop webcam, USB camera, an iPhone via macOS Continuity Camera)
or a URL (phone IP-camera app: http://PHONE-IP:8080/video, rtsp://...).
List the cameras on this computer:  python camera.py

A background thread keeps only the newest frame, so callers never see stale,
buffered frames (same idea as tag_test.Reader).
"""
import sys
import threading
import time

import cv2

WINDOWS = sys.platform == "win32"


def _capture(index):
    """VideoCapture for an index; on Windows DirectShow first (MSMF, the default, can take many seconds to open)."""
    if WINDOWS:
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if cap.isOpened():
            return cap
        cap.release()
    return cv2.VideoCapture(index)


def parse_cam(spec):
    """'0' -> 0 (camera index); anything else (http://phone:8080/video, rtsp://..., a file) stays a string."""
    s = str(spec).strip()
    return int(s) if s.lstrip("-").isdigit() else s


def open_capture(index=0, width=None, height=None):
    index = parse_cam(index)
    cap = _capture(index) if isinstance(index, int) else cv2.VideoCapture(index)
    if not cap.isOpened():
        if isinstance(index, str):
            raise SystemExit(f"cannot open {index} (phone IP-camera app running? same Wi-Fi? URL from the app?)")
        raise SystemExit(f"cannot open camera {index} (python camera.py lists the cameras; allow camera access: "
                         f"Windows Settings > Privacy & security > Camera > desktop apps; macOS System Settings > "
                         f"Privacy & Security > Camera; close other apps using the camera, e.g. Teams/Zoom)")
    if isinstance(index, str):          # network stream: no size control, keep the stream's own
        return cap
    if WINDOWS and width and width > 640:   # DirectShow: ask for MJPG, or HD falls back to a few fps
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    if width:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    if height:
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class Reader(threading.Thread):
    """Reads the camera continuously; latest() returns (seq, BGR frame) or None."""

    def __init__(self, index=0, width=None, height=None):
        super().__init__(daemon=True)
        self.cap = open_capture(index, width, height)
        self.lock = threading.Lock()
        self.frame = None
        self.seq = 0
        self.running = True
        self.error = None

    def run(self):
        fails = 0
        while self.running:
            ok, img = self.cap.read()
            if not ok:
                fails += 1
                if fails > 50:
                    self.error = "camera stopped sending frames"
                    return
                time.sleep(0.02)
                continue
            fails = 0
            with self.lock:
                self.seq += 1
                self.frame = (self.seq, img)

    def latest(self):
        with self.lock:
            return self.frame

    def wait_frame(self, after_seq=0, timeout=3.0):
        """Block until a frame newer than after_seq arrives; returns (seq, frame)."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            f = self.latest()
            if f and f[0] > after_seq:
                return f
            if self.error:
                break
            time.sleep(0.005)
        raise RuntimeError(self.error or "no frame from camera")

    def close(self):
        self.running = False
        self.join(timeout=1)
        self.cap.release()


def list_cameras(max_index=6):
    """[(index, width, height)] of the cameras OpenCV can open."""
    found = []
    try:                                     # probing missing indexes makes OpenCV print errors
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
    except AttributeError:
        pass
    for i in range(max_index):
        cap = _capture(i)
        if cap.isOpened():
            ok, f = cap.read()
            if ok:
                found.append((i, f.shape[1], f.shape[0]))
        cap.release()
    return found


if __name__ == "__main__":
    cams = list_cameras()
    for i, w, h in cams:
        print(f"camera {i}: {w}x{h}")
    if not cams:
        print("no cameras found (allow camera access for desktop apps / the terminal in the OS privacy settings)")
    print("Phone: an IP-camera app gives a URL to pass as --cam, or use the web UI's /send page (rua_web/README.md).")
