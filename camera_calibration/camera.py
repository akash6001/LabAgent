"""USB camera reader (OpenCV VideoCapture). Replaces the reference's XIAO serial Reader.

A background thread keeps only the newest frame, so callers never see stale,
buffered frames (same idea as tag_test.Reader).
"""
import threading
import time

import cv2


def open_capture(index=0, width=None, height=None):
    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        raise SystemExit(f"cannot open camera {index} (try --cam 1, and allow camera access for the terminal "
                         f"in System Settings > Privacy & Security > Camera)")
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
