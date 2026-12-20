"""Relay a running Windows phone camera to LabAgent without restarting the sender.

Run with the same Windows Python installation as rua_web/server.py. The existing
MJPEG feed includes the camera overlays. Newly started servers can instead call
send_frame from a background worker with the original browser JPEG.
"""

import json
import ssl
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path

CERT = Path(__file__).resolve().parent / "data" / "cert.pem"
HOST = "127.0.0.1"
INTERVAL = 0.2
MAX_FRAME = 4_000_000


class _EmbeddedRelay(Exception):
    """The newly started phone server forwards original JPEGs itself."""


class RawRelay:
    """Single background POST at a time. BrowserFeed serializes calls to offer."""

    def __init__(self):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="phone-relay")
        self.pending = None
        self.latest = self.next_send = 0.0
        self.previous = None

    def offer(self, jpeg, received):
        if received <= self.latest or not _jpeg(jpeg):
            return
        self.latest = received
        if received < self.next_send or (self.pending and not self.pending.done()):
            return
        checksum = zlib.crc32(jpeg)
        if checksum == self.previous or time.monotonic() - received >= INTERVAL:
            return
        self.previous = checksum
        self.pending = self.worker.submit(self._send, jpeg, received)

    def _send(self, jpeg, received):
        now = time.monotonic()
        if self.latest == received and 0 <= now - received < INTERVAL:
            self.next_send = now + INTERVAL
            send_frame(jpeg)


def _jpeg(data):
    return 4 <= len(data) <= MAX_FRAME and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")


def send_frame(jpeg: bytes) -> bool:
    """Post once to loopback. The caller should drop frames while this call is busy."""
    if not _jpeg(jpeg):
        return False
    try:
        with closing(HTTPConnection(HOST, 8810, timeout=0.5)) as conn:
            conn.request(
                "POST",
                "/api/phone-frame",
                body=jpeg,
                headers={"X-LabAgent": "1", "Content-Type": "image/jpeg"},
            )
            with conn.getresponse() as reply:
                return 200 <= reply.status < 300
    except (OSError, HTTPException):
        return False


def _certificate():
    pem = CERT.read_text(encoding="ascii")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # The self-signed camera certificate names rua-web rather than the loopback IP.
    context.check_hostname = False
    context.load_verify_locations(cadata=pem)
    return context, ssl.PEM_cert_to_DER_cert(pem)


@contextmanager
def _get(tls, path):
    context, pinned = tls
    with closing(HTTPSConnection(HOST, 8000, context=context, timeout=1)) as conn:
        conn.connect()
        if conn.sock.getpeercert(binary_form=True) != pinned:
            raise ssl.SSLError("Camera certificate changed.")
        conn.request("GET", path)
        with conn.getresponse() as reply:
            if reply.status != 200:
                raise ConnectionError("Camera unavailable.")
            yield reply


def _check_sender(tls):
    with _get(tls, "/api/state") as response:
        state = json.loads(response.read(1_000_000))
    if state.get("phone_relay") == "embedded":
        raise _EmbeddedRelay
    main = state["cams"]["main"]
    if state["sender"]["connected"] is not True or main["spec"] != "browser" or main["status"] != "ok":
        raise ConnectionError("Waiting for the phone camera.")


def _read_frame(stream):
    if stream.readline(64) != b"--frame\r\n":
        raise ValueError("Camera stream ended.")
    received = time.monotonic()
    if stream.readline(64).lower() != b"content-type: image/jpeg\r\n":
        raise ValueError("Expected a JPEG frame.")
    prefix, _, length = stream.readline(64).lower().partition(b":")
    if prefix != b"content-length" or not length.strip().isdigit():
        raise ValueError("Missing frame length.")
    size = int(length)
    if not 4 <= size <= MAX_FRAME or stream.readline(4) != b"\r\n":
        raise ValueError("Invalid frame length.")
    jpeg = stream.read(size)
    if len(jpeg) != size or not _jpeg(jpeg) or stream.read(2) != b"\r\n":
        raise ValueError("Incomplete JPEG frame.")
    return received, jpeg


def _forward(tls, received, jpeg):
    _check_sender(tls)
    stamp = time.monotonic()
    if stamp - received >= INTERVAL:
        raise ConnectionError("Frame expired before forwarding.")
    if not send_frame(jpeg):
        raise ConnectionError("LabAgent unavailable.")
    return stamp


def _relay(tls):
    _check_sender(tls)
    with _get(tls, "/stream/main.mjpg") as stream, ThreadPoolExecutor(max_workers=1) as worker:
        if stream.getheader("Content-Type") != "multipart/x-mixed-replace; boundary=frame":
            raise ValueError("Unexpected camera stream.")
        # The first part is cached even when the browser has stopped uploading.
        previous = zlib.crc32(_read_frame(stream)[1])
        pending, next_send = None, 0.0
        last_read = time.monotonic()
        while True:
            # Drain the socket continuously. Never queue a second image behind a slow POST.
            received, jpeg = _read_frame(stream)
            if received - last_read >= 1:
                # A sleeping process may wake up to queued bytes in the socket.
                raise ConnectionError("Camera stream paused.")
            last_read = received
            checksum = zlib.crc32(jpeg)
            duplicate = checksum == previous
            previous = checksum
            if pending is not None:
                if not pending.done():
                    continue
                next_send = pending.result() + INTERVAL
                pending = None
            if not duplicate and received >= next_send:
                pending = worker.submit(_forward, tls, received, jpeg)


def main():
    try:
        tls = _certificate()
    except (OSError, ValueError):
        raise SystemExit(
            "Cannot load the phone server certificate from rua_web/data/cert.pem."
        ) from None
    print("Waiting for fresh browser frames. Press Ctrl+C to stop the relay.", flush=True)
    while True:
        try:
            _relay(tls)
        except _EmbeddedRelay:
            return
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            # Close the old stream. A new connection always discards its first frame.
            time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
