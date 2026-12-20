"""RUA web interface: live arm scene, camera with CV overlays, beaker measurements, agent prompt.

The camera stream is a LAPTOP or PHONE camera watching the scene (not the arm's wrist camera,
which can't see the beaker once it is grabbed).

    python rua_web/server.py                     # laptop camera 0, http://localhost:8000
    python rua_web/server.py --list-cams         # which camera index is which
    python rua_web/server.py --phone             # phone browser camera: open the printed https://.../send on the phone
    python rua_web/server.py --cam http://PHONE-IP:8080/video     # phone IP-camera app
    python rua_web/server.py --cam demo.mp4      # a video/image file instead of a camera

Standard library HTTP server + OpenCV + numpy + PyYAML. MuJoCo optional. Every part that is
missing (camera, MuJoCo, SDK) shows a placeholder instead of stopping the server. No camera calibration
is needed: the RUA does the picking itself; this page only watches (tags, tilt, liquid level).
"""
import argparse
import csv
import json
import os
import re
import secrets
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import traceback
from http.client import HTTPConnection, HTTPException
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
for _d in (HERE.parent / "camera_calibration", HERE.parent):      # repo layout / local layout
    if (_d / "vision.py").is_file():      # shared helpers: ArUco detector, camera reader, sdk_bridge
        sys.path.insert(0, str(_d))
        HELPERS_DIR = _d
        break
else:
    sys.exit("can't find vision.py / sdk_bridge.py (expected in ../camera_calibration or ..)")
sys.path.insert(0, str(HERE))

import level as lv  # noqa: E402
import sdk_bridge  # noqa: E402
import vision as vz  # noqa: E402

if __package__:
    from . import bridge
else:
    import bridge

DATA = HERE / "data"
SCENE_ASSETS = HERE.parent / ".tools" / "labagent-scene"
MODEL_PATH = re.compile(
    r"/model/[A-Za-z0-9_-]{1,80}/(?:robot\.urdf|(?:soft-gripper-camera/)?[a-zA-Z0-9_-]{1,160}\.stl)"
)
SCENE_FIELDS = ("online", "mode", "arm", "jointNames", "measuredJoints", "gripperOpening", "basePose", "age_ms")
STAGES = {1: "Pick up the beaker", 2: "Pour", 3: "Measure level before / after pouring",
          4: "Striped background behind the beaker"}
CONSISTENT_N = 5          # this many successes in a row = "works consistently"
STREAM_W = 960
GREEN, YELLOW, BLACK = (0, 220, 0), (0, 220, 255), (0, 0, 0)


def put(img, txt, org, col, fs=0.55, lw=1):
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_SIMPLEX, fs, BLACK, lw + 3, cv2.LINE_AA)
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_SIMPLEX, fs, col, lw, cv2.LINE_AA)


# ---------------------------------------------------------------- frame sources
class FileSource:
    """A still image or a looping video, at its own frame rate."""

    def __init__(self, path):
        self.path = str(path)
        self.img = cv2.imread(self.path)
        self.cap = None if self.img is not None else cv2.VideoCapture(self.path)
        if self.img is None and not self.cap.isOpened():
            raise RuntimeError(f"cannot open {path}")
        self.dt = 1.0 / (self.cap.get(cv2.CAP_PROP_FPS) or 15) if self.cap else 1 / 15

    def read(self):
        time.sleep(self.dt)
        if self.img is not None:
            return self.img.copy()
        ok, f = self.cap.read()
        if not ok:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, f = self.cap.read()
        return f if ok else None

    def close(self):
        if self.cap:
            self.cap.release()


class CamSource:
    """Camera index (laptop / USB / Continuity Camera) or stream URL (phone IP-camera app)."""

    def __init__(self, index, width, height):
        from camera import Reader, parse_cam
        try:
            self.r = Reader(parse_cam(index), width, height)
        except SystemExit as e:            # camera.open_capture exits with a message
            raise RuntimeError(str(e)) from None
        self.r.start()
        self.seq = 0

    def read(self):
        self.seq, f = self.r.wait_frame(self.seq)
        return f

    def close(self):
        self.r.close()


class BrowserFeed:
    """Frames POSTed by the /send page (a phone's or laptop's browser camera)."""

    def __init__(self, relay=False):
        self.cond = threading.Condition()
        self.relay = bridge.RawRelay() if relay else None
        self.frame, self.seq, self.t_last, self.agent = None, 0, 0.0, ""

    def post(self, jpeg, agent="", *, received=None):
        received = time.monotonic() if received is None else received
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("not a JPEG")
        with self.cond:
            self.frame, self.seq, self.t_last, self.agent = img, self.seq + 1, time.time(), agent
            self.cond.notify_all()
            if self.relay:
                self.relay.offer(jpeg, received)

    def connected(self):
        return time.time() - self.t_last < 3


class BrowserSource:
    def __init__(self, feed, hint):
        self.feed, self.hint, self.seq = feed, hint, feed.seq

    def read(self):
        with self.feed.cond:
            if not self.feed.cond.wait_for(lambda: self.feed.seq != self.seq, timeout=5):
                raise RuntimeError(f"waiting for the phone/laptop browser camera: open {self.hint} on it and press Start")
            self.seq = self.feed.seq
            return self.feed.frame

    def close(self):
        pass


class SdkSource:
    """The arm's own (wrist) camera via the SDK. Not used for the scene: it can't see the beaker once grabbed."""

    def read(self):
        time.sleep(1 / 30)
        return sdk_bridge.get_sdk_frame()

    def close(self):
        pass


def open_source(spec, width, height, app):
    spec = str(spec)
    if spec == "browser":
        return BrowserSource(app.feed, app.send_url)
    if spec == "sdk":
        return SdkSource()
    if spec.lstrip("-").isdigit() or "://" in spec:
        return CamSource(spec, width, height)
    return FileSource(spec)


def source_label(spec):
    spec = str(spec)
    if spec == "browser":
        return "phone/browser camera"
    if spec == "sdk":
        return "arm camera (SDK)"
    if spec.lstrip("-").isdigit():
        return f"camera {spec}"
    if "://" in spec:
        return "network camera"
    return Path(spec).name


# ---------------------------------------------------------------- camera pipeline
class Pipeline(threading.Thread):
    """Reads one camera, runs the CV, draws overlays, keeps the newest JPEG."""

    def __init__(self, name, spec, app, do_level):
        super().__init__(daemon=True)
        self.name, self.spec, self.app, self.do_level = name, spec, app, do_level
        self.status, self.message = "starting", ""
        self.jpeg, self.seq, self.size, self.fps = None, 0, None, 0.0
        self.frame = None
        self.tags = []
        self.running = True

    def run(self):
        while self.running:
            try:
                src = open_source(self.spec, *self.app.cam_size, self.app)
            except Exception as e:                      # noqa: BLE001
                self.status, self.message = "error", f"{source_label(self.spec)}: {e}"
                time.sleep(3)                           # keep retrying: plug the camera in any time
                continue
            n, t_fps = 0, time.time()
            try:
                while self.running:
                    img = src.read()
                    if img is None:
                        raise RuntimeError("no frame")
                    if img.ndim == 2:
                        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
                    self.process(img)
                    self.status, self.message = "ok", ""          # only once frames actually arrive
                    n += 1
                    if time.time() - t_fps > 1:
                        self.fps, n, t_fps = n / (time.time() - t_fps), 0, time.time()
            except NotImplementedError as e:
                self.status, self.message = "error", f"{e} (sdk_bridge.py)"
                time.sleep(3)
            except Exception as e:                      # noqa: BLE001
                waiting = str(self.spec) == "browser"
                self.status, self.message = ("waiting" if waiting else "error"), f"{source_label(self.spec)}: {e}"
                if not waiting:
                    traceback.print_exc()
                time.sleep(1)
            finally:
                src.close()

    def process(self, img):
        app = self.app
        self.frame = img
        self.size = (img.shape[1], img.shape[0])
        raw = vz.detect_aruco(img)
        tags_px = dict(raw)
        # tags in image pixels; angle = rotation of the tag's top edge in the picture (deg)
        self.tags = [dict(id=i, u=round(float(q[:, 0].mean()), 1), v=round(float(q[:, 1].mean()), 1),
                          angle_deg=round(lv.tag_angle(q), 1) + 0.0) for i, q in raw]
        res = None
        if self.do_level:
            with app.lock:
                res = app.meter.measure(img, tags_px)
            app.level = res
        # ---- overlays, drawn on the downscaled stream image
        s = min(1.0, STREAM_W / img.shape[1])
        view = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img.copy()
        ov = app.settings["overlays"]
        ui = view.shape[1] / 480            # the stream is shown small in the right column: big text
        lw = max(1, round(ui))
        if ov["tags"]:
            for i, q in raw:
                qq = (q * s).astype(np.int32)
                cv2.polylines(view, [qq], True, GREEN, lw + 1, cv2.LINE_AA)
                txt = f"id{i}"
                put(view, txt, (int(qq[:, 0].min()), max(int(20 * ui), int(qq[:, 1].min() - 8 * ui))), GREEN, 0.5 * ui, lw)
        if res is not None:
            lv.draw(view, res, s, show_level=ov["level"], show_tilt=ov["tilt"], ui=ui)
        hud = f"{self.name}  {self.fps:4.1f} fps"
        if self.do_level:
            hud += f"  level: {app.settings['level']['mode']}"
        put(view, hud, (int(8 * ui), view.shape[0] - int(10 * ui)), YELLOW, 0.45 * ui, lw)
        ok, buf = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 78])
        if ok:
            self.jpeg, self.seq = buf.tobytes(), self.seq + 1


# ---------------------------------------------------------------- app state
class App:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.feed = BrowserFeed(relay=args.phone and args.cam == "browser")
        self.key = args.key
        self.base_url = args.base_url
        self.sender_key = secrets.token_urlsafe(16) if args.key else None
        self.send_url = f"{args.base_url}/send" + (f"?key={self.sender_key}" if self.sender_key else "")
        self.cam_size = (args.width, args.height)
        DATA.mkdir(exist_ok=True)
        self.settings_path, self.session_path = DATA / "settings.json", DATA / "session.json"
        self.settings = dict(level=dict(lv.DEFAULTS), overlays=dict(tags=True, level=True, tilt=True))
        if self.settings_path.is_file():
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.settings["level"].update(saved.get("level", {}))
            self.settings["overlays"].update(saved.get("overlays", {}))
        self.meter = lv.LevelMeter(self.settings["level"])
        self.level = None
        self.session = dict(stage=1, trials={str(k): [] for k in STAGES}, measurements=[])
        if self.session_path.is_file():
            self.session.update(json.loads(self.session_path.read_text(encoding="utf-8")))
        self.agent = dict(running=False, log=[], connected=None)
        self.stop_msg = ""
        sdk_bridge.set_level_source(lambda: self.level)
        sdk_bridge.set_tags_source(lambda: self.pipes["main"].tags)
        # cameras
        self.pipes = {"main": Pipeline("main", args.cam, self, do_level=args.level_cam is None)}
        if args.level_cam is not None:
            self.pipes["level"] = Pipeline("level", args.level_cam, self, do_level=True)
        for p in self.pipes.values():
            p.start()
        # The physical view never substitutes a simulated pose when telemetry is lost.
        self.live_scene = args.phone or args.no_sim or (SCENE_ASSETS / "scene.js").is_file()
        self.sim = None
        if not self.live_scene:
            if sys.platform.startswith("linux"):
                # offscreen GL from a background thread: EGL is the reliable choice on Linux
                os.environ.setdefault("MUJOCO_GL", "egl")
            from sim import Sim
            self.sim = Sim(sdk_bridge, beaker_cb=self.sim_beaker)
            self.sim.start()

    @property
    def level_pipe(self):
        return self.pipes.get("level", self.pipes["main"])

    def save(self):
        self.settings_path.write_text(json.dumps(self.settings, indent=1), encoding="utf-8")
        self.session_path.write_text(json.dumps(self.session, indent=1), encoding="utf-8")

    def sim_beaker(self):
        """The sim beaker's fill follows the measured level (its position stays fixed)."""
        out = {}
        if self.level and self.level.get("frac") is not None:
            out["frac"] = self.level["frac"]
        return out

    # ---- stage / trials
    def stage_info(self):
        st = []
        for k, name in STAGES.items():
            tr = self.session["trials"].get(str(k), [])
            streak = 0
            for t in reversed(tr):
                if not t["ok"]:
                    break
                streak += 1
            st.append(dict(stage=k, name=name, n=len(tr), ok=sum(t["ok"] for t in tr), streak=streak,
                           consistent=streak >= CONSISTENT_N, recent=[t["ok"] for t in tr[-10:]]))
        return st

    def accuracy(self):
        """Measurement error vs. typed true ml, per detection mode (decides whether stage 4 is needed)."""
        out = {}
        for m in self.session["measurements"]:
            if m.get("actual_ml") is not None and m.get("ml") is not None:
                out.setdefault(m["mode"], []).append(m["ml"] - m["actual_ml"])
        return {k: dict(n=len(v), mean_abs=round(float(np.mean(np.abs(v))), 2), max_abs=round(float(np.max(np.abs(v))), 2))
                for k, v in out.items()}

    def state(self):
        def cam(p):
            return dict(status=p.status, message=p.message, fps=round(p.fps, 1), size=p.size, spec=str(p.spec),
                        label=source_label(p.spec), browser=str(p.spec) == "browser")
        sim = self.sim
        meas = self.session["measurements"]
        last = {k: next((m for m in reversed(meas) if m["kind"] == k), None) for k in ("initial", "final")}
        poured = None
        if last["initial"] and last["final"] and last["initial"]["ml"] is not None and last["final"]["ml"] is not None:
            poured = round(last["initial"]["ml"] - last["final"]["ml"], 2)
        return dict(
            cams={k: cam(p) for k, p in self.pipes.items()},
            phone_relay="embedded" if self.feed.relay else "off",
            level_cam="level" if "level" in self.pipes else "main",
            send_url=self.send_url, sender=dict(connected=self.feed.connected(), agent=self.feed.agent[:80]),
            live_scene=self.live_scene,
            sim=dict(status="off" if sim is None else sim.status,
                     message="started with --no-sim" if sim is None else sim.message,
                     mirroring=bool(sim and sim.mirroring), joint_msg="" if sim is None else sim.joint_msg),
            agent=dict(running=self.agent["running"], connected=self.agent["connected"], log=self.agent["log"][-60:]),
            stop_msg=self.stop_msg,
            level=self.level, tags=self.pipes["main"].tags,
            settings=self.settings,
            stage=self.session["stage"], stages=self.stage_info(), consistent_n=CONSISTENT_N,
            measurements=meas[-12:], last=last, poured=poured, accuracy=self.accuracy(),
        )

    # ---- actions
    def record_measurement(self, kind, actual_ml=None):
        p = self.level_pipe
        vals, tilts, note = [], [], ""
        t_end = time.time() + 1.5                       # median over ~1.5 s of frames
        last_seq = -1
        while time.time() < t_end:
            r = self.level
            if p.seq != last_seq and r:
                last_seq = p.seq
                if r["ok"] and r["ml"] is not None:
                    vals.append(r["ml"])
                    if r["tilt_deg"] is not None:
                        tilts.append(r["tilt_deg"])
                elif r.get("note"):
                    note = r["note"]
            time.sleep(0.03)
        ml = round(float(np.median(vals)), 2) if vals else None
        row = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), stage=self.session["stage"], kind=kind, ml=ml,
                   spread=round(float(np.ptp(vals)), 2) if vals else None, frames=len(vals),
                   mode=self.settings["level"]["mode"], tilt_deg=round(float(np.median(tilts)), 1) if tilts else None,
                   actual_ml=actual_ml, note=note if ml is None else "")
        if vals and np.ptp(vals) > 2.0:
            row["note"] = f"level moved {np.ptp(vals):.1f} ml while measuring: keep the beaker still"
        self.session["measurements"].append(row)
        self.save()
        f = DATA / "measurements.csv"
        new = not f.is_file()
        with f.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)
        return row

    def agent_log(self, text):
        self.agent["log"].append(dict(t=time.strftime("%H:%M:%S"), text=str(text)))

    def run_agent(self, prompt):
        if self.agent["running"]:
            return False
        self.agent["running"] = True
        self.agent_log(f"> {prompt}")
        st = self.session["stage"]
        context = dict(stage=st, stage_name=STAGES[st], level=self.level,
                       tags=self.pipes["main"].tags, level_mode=self.settings["level"]["mode"])

        def work():
            try:
                ans = sdk_bridge.run_agent(prompt, context, self.agent_log)
                self.agent["connected"] = True
                self.agent_log(ans if ans else "(done)")
            except NotImplementedError as e:
                self.agent["connected"] = False
                self.agent_log(f"Agent not connected yet: {e} in sdk_bridge.py")
            except Exception as e:                      # noqa: BLE001
                self.agent_log(f"agent error: {e}")
                traceback.print_exc()
            finally:
                self.agent["running"] = False
        threading.Thread(target=work, daemon=True).start()
        return True

    def stop(self):
        try:
            sdk_bridge.stop_arm()
            self.stop_msg = f"{time.strftime('%H:%M:%S')} stop sent"
        except NotImplementedError:
            self.stop_msg = "STOP is NOT wired to the arm yet (TODO(SDK) stop_arm): use the hardware e-stop / power"
        except Exception as e:                          # noqa: BLE001
            self.stop_msg = f"stop failed: {e} - use the hardware e-stop / power"
        self.agent_log(self.stop_msg)
        return self.stop_msg


# ---------------------------------------------------------------- HTTP
class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second server silently share the port: keep it off there.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        # HTTPServer.server_bind calls socket.getfqdn(), a reverse-DNS lookup that can hang
        # for a long time on some networks (and on macOS); the name is never needed here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css"), "/send": ("send.html", "text/html; charset=utf-8"),
          "/send.js": ("send.js", "text/javascript")}
MAX_FRAME = 8 * 1024 * 1024
DENIED = (b"<!doctype html><meta name=viewport content='width=device-width'><body style='font:16px system-ui;padding:2em'>"
          b"<h3>Access key needed</h3>Open the address printed in the server's terminal (it ends in <code>?key=...</code>).")


def scene_asset(name):
    """Only the local viewer's JS modules. No absolute paths, dot segments or external symlinks."""
    if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.js", name):
        return None
    try:
        target = (SCENE_ASSETS / name).resolve(strict=True)
        if target.is_relative_to(SCENE_ASSETS.resolve()) and target.is_file():
            return target.read_bytes()
    except (OSError, RuntimeError):
        pass
    return None


def scene_read(path):
    """Read selected public display data. Never forward query strings, cookies or redirects."""
    state = path == "/api/scene"
    if not state and not MODEL_PATH.fullmatch(path):
        return 404, {"error": "not found"}, "application/json"
    limit = 65536 if state else 16 * 1024 * 1024
    conn = HTTPConnection("127.0.0.1", 8810, timeout=1 if state else 5)
    try:
        conn.request("GET", path)
        with conn.getresponse() as response:
            if response.status == 200:
                body = response.read(limit + 1)
                if 0 < len(body) <= limit:
                    if state:
                        data = json.loads(body)
                        if isinstance(data, dict):
                            return 200, {k: data[k] for k in SCENE_FIELDS if k in data}, "application/json"
                    else:
                        mime = "application/xml" if path.endswith(".urdf") else "model/stl"
                        return 200, body, mime
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        conn.close()
    if state:
        return 200, {"online": False, "mode": "offline"}, "application/json"
    return 503, {"error": "Robot geometry unavailable"}, "application/json"


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):         # quiet: only errors
            pass

        def allowed(self):
            """Loopback is always allowed. Others need the key: ?key=... once (sets a cookie), then the cookie."""
            self.cookie_out = None
            if app.key is None or self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                return True
            url = urlsplit(self.path)
            q = parse_qs(url.query).get("key", [None])[0]
            c = SimpleCookie(self.headers.get("Cookie", ""))
            if (self.command, url.path) in {("GET", "/send"), ("GET", "/send.js"),
                                             ("GET", "/style.css"), ("POST", "/api/frame")}:
                if q and secrets.compare_digest(q, app.sender_key):
                    secure = "; Secure" if app.args.https else ""
                    self.cookie_out = f"rua_sender={app.sender_key}; Path=/; HttpOnly; SameSite=Strict{secure}"
                    return True
                if "rua_sender" in c and secrets.compare_digest(c["rua_sender"].value, app.sender_key):
                    return True
            if q is not None and secrets.compare_digest(q, app.key):
                secure = "; Secure" if app.args.https else ""
                self.cookie_out = f"rua_key={app.key}; Path=/; HttpOnly; SameSite=Strict; Max-Age=86400{secure}"
                return True
            return "rua_key" in c and secrets.compare_digest(c["rua_key"].value, app.key)

        def send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else json.dumps(body, default=float).encode()
            self.send_response(code)
            if getattr(self, "cookie_out", None):
                self.send_header("Set-Cookie", self.cookie_out)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            path = self.path.split("?")[0]
            if not self.allowed():
                return self.send(403, DENIED, "text/html; charset=utf-8")
            if path == "/favicon.ico":
                return self.send(204, b"", "image/x-icon")
            if path in STATIC:
                name, ctype = STATIC[path]
                return self.send(200, (HERE / "static" / name).read_bytes(), ctype)
            if path.startswith("/scene-assets/"):
                module = scene_asset(path.removeprefix("/scene-assets/"))
                if module is None:
                    return self.send(404, {"error": "Scene module unavailable"})
                return self.send(200, module, "text/javascript")
            if path == "/api/scene" or path.startswith("/model/"):
                return self.send(*scene_read(path))
            if path == "/api/state":
                return self.send(200, app.state())
            if path.startswith("/stream/") and path.endswith(".mjpg"):
                return self.stream(path[len("/stream/"):-len(".mjpg")])
            if path.startswith("/snapshot/") and path.endswith(".jpg"):
                src = self.source(path[len("/snapshot/"):-len(".jpg")])
                if src is None or src.jpeg is None:
                    return self.send(503, {"error": "no frame"})
                return self.send(200, src.jpeg, "image/jpeg")
            self.send(404, {"error": "not found"})

        def source(self, name):
            return app.sim if name == "sim" else app.pipes.get(name)

        def stream(self, name):
            src = self.source(name)
            if src is None:
                return self.send(404, {"error": f"no stream {name}"})
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            last = -1
            try:
                while True:
                    if src.jpeg is not None and src.seq != last:
                        last, jpg = src.seq, src.jpeg
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                        self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            self.close_connection = True

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not self.allowed():
                return self.send(403, {"error": "access key needed: open the URL printed by the server"})
            if n > MAX_FRAME:
                return self.send(413, {"error": "too large"})
            if self.path.split("?")[0] == "/api/frame":       # JPEG from the /send page
                try:
                    received = time.monotonic()
                    app.feed.post(self.rfile.read(n), self.headers.get("User-Agent", ""), received=received)
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
                return self.send(200, {"ok": True, "streams": [k for k, p in app.pipes.items() if str(p.spec) == "browser"]})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                out = self.action(self.path.split("?")[0], body)
            except (ValueError, KeyError, TypeError) as e:
                return self.send(400, {"error": str(e)})
            if out is None:
                return self.send(404, {"error": "not found"})
            self.send(200, out)

        def action(self, path, b):
            cfg = app.settings["level"]
            if path == "/api/settings":
                with app.lock:
                    for k in ("mode", "ml_top", "ml_bottom", "beaker_tag_id", "min_contrast"):
                        if k in b:
                            v = b[k]
                            if k == "mode" and v not in ("plain", "stripes"):
                                raise ValueError("mode must be plain or stripes")
                            if k == "beaker_tag_id":
                                v = None if v in (None, "") else int(v)
                            elif k != "mode":
                                v = float(v)
                            cfg[k] = v
                    for k, v in b.get("overlays", {}).items():
                        if k in app.settings["overlays"]:
                            app.settings["overlays"][k] = bool(v)
                    app.meter.history.clear()
                app.save()
                return {"ok": True}
            if path == "/api/roi":
                p = app.level_pipe
                if p.size is None:
                    raise ValueError("no camera frame yet")
                w, h = p.size
                q = np.array(b["quad_norm"], float).reshape(4, 2) * (w, h)
                tags_px = dict(vz.detect_aruco(p.frame))
                with app.lock:
                    app.meter.set_roi(q, tags_px, (w, h))
                app.save()
                return {"ok": True, "tied_to_tag": cfg.get("roi_in_tag") is not None}
            if path == "/api/roi/clear":
                with app.lock:
                    cfg.update(roi=None, roi_size=None, roi_in_tag=None)
                app.save()
                return {"ok": True}
            if path == "/api/stage":
                s = int(b["stage"])
                if s not in STAGES:
                    raise ValueError("stage 1-4")
                app.session["stage"] = s
                if s == 4 and cfg["mode"] != "stripes":
                    cfg["mode"] = "stripes"
                    app.meter.history.clear()
                app.save()
                return {"ok": True}
            if path == "/api/trial":
                st = str(app.session["stage"])
                app.session["trials"].setdefault(st, []).append(
                    dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), ok=bool(b["ok"]), note=str(b.get("note", ""))[:200]))
                app.save()
                return {"ok": True}
            if path == "/api/trial/undo":
                tr = app.session["trials"].get(str(app.session["stage"]), [])
                if tr:
                    tr.pop()
                app.save()
                return {"ok": True}
            if path == "/api/measure":
                if b.get("kind") not in ("initial", "final", "check"):
                    raise ValueError("kind: initial | final | check")
                a = b.get("actual_ml")
                return app.record_measurement(b["kind"], None if a in (None, "") else float(a))
            if path == "/api/agent":
                prompt = str(b.get("prompt", "")).strip()
                if not prompt:
                    raise ValueError("empty prompt")
                return {"ok": app.run_agent(prompt), "busy": app.agent["running"]}
            if path == "/api/stop":
                return {"message": app.stop()}
            if path == "/api/sim/view":
                if app.sim is None:
                    return {"ok": False}
                if b.get("reset"):
                    app.sim.reset_view()
                if "dx" in b:
                    app.sim.orbit(float(b["dx"]), float(b.get("dy", 0)))
                if "zoom" in b:
                    app.sim.zoom(float(b["zoom"]))
                return {"ok": True}
            return None
    return H


def lan_ip():
    """This computer's address on the local network (UDP connect sends no packets)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s_:
            s_.connect(("10.255.255.255", 1))
            return s_.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())


def self_signed_cert():
    """data/cert.pem + data/key.pem, made once: with the `cryptography` package (pip, works on Windows)
    or else the openssl command (macOS/Linux)."""
    DATA.mkdir(exist_ok=True)
    cert, key = DATA / "cert.pem", DATA / "key.pem"
    if cert.is_file() and key.is_file():
        return str(cert), str(key)
    try:
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rua-web")])
        now = datetime.datetime.now(datetime.timezone.utc)
        c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=60)).sign(k, hashes.SHA256()))
        key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                        serialization.NoEncryption()))
        cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
        return str(cert), str(key)
    except ImportError:
        pass
    try:
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                        "-out", str(cert), "-days", "60", "-subj", "/CN=rua-web"],
                       check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as e:
        sys.exit(f"--phone/--https needs a certificate: run  pip install cryptography  ({e}). Or use a phone "
                 f"IP-camera app with --cam http://PHONE-IP:PORT/video instead.")
    return str(cert), str(key)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cam", default="0", help="scene camera: index (laptop/USB), phone IP-camera URL, 'browser' "
                    "(the /send page on a phone), a video/image file, or 'sdk' (arm camera)")
    ap.add_argument("--level-cam", default=None, help="a second camera just for the beaker (default: the scene camera)")
    ap.add_argument("--phone", action="store_true", help="phone browser camera: same as --cam browser --host 0.0.0.0 --https")
    ap.add_argument("--https", action="store_true", help="serve HTTPS (self-signed); phones only allow the camera over HTTPS")
    ap.add_argument("--key", default="auto", help="access key when reachable from other computers ('none' = no key)")
    ap.add_argument("--list-cams", action="store_true", help="list camera indexes and exit")
    ap.add_argument("--width", type=int, default=1280, help="camera width to ask for (index cameras)")
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to allow other computers (no password! it can move the arm)")
    ap.add_argument("--no-sim", action="store_true", help="don't start MuJoCo")
    args = ap.parse_args()
    if args.list_cams:
        from camera import list_cameras
        cams = list_cameras()
        print("\n".join(f"camera {i}: {w}x{h}" for i, w, h in cams) or "no cameras found")
        return
    if args.phone:
        args.https = True
        if args.host == "127.0.0.1":
            args.host = "0.0.0.0"
        if args.cam == "0":
            args.cam = "browser"
    local_only = args.host in ("127.0.0.1", "localhost", "::1")
    args.key = None if local_only or args.key == "none" else (secrets.token_urlsafe(6) if args.key == "auto" else args.key)
    scheme = "https" if args.https else "http"
    lan = lan_ip() if args.host in ("0.0.0.0", "::") else args.host
    args.base_url = f"{scheme}://{'localhost' if local_only else lan}:{args.port}"
    app = App(args)
    srv = Server((args.host, args.port), make_handler(app))
    if args.https:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*self_signed_cert())
        # handshake in the handler thread, so one slow client can't block the server
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    k = f"?key={args.key}" if args.key else ""
    print(f"RUA web UI:   {scheme}://localhost:{args.port}" + (f"   or from another device: {args.base_url}/{k}" if not local_only else ""))
    if any(str(p.spec) == "browser" for p in app.pipes.values()):
        print(f"PHONE CAMERA: open  {app.send_url}  on the phone (same Wi-Fi), accept the certificate warning, press Start")
    if args.key:
        print("  Share the PHONE CAMERA link for video only. Keep the web UI control key private.")
    print(f"  helpers from {HELPERS_DIR}.  Ctrl+C to quit")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for p in app.pipes.values():
            p.running = False
        if app.sim:
            app.sim.running = False
        app.save()


if __name__ == "__main__":
    main()
