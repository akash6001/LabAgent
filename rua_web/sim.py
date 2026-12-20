"""MuJoCo view of the SO-101 for the web UI: renders offscreen to JPEG frames.

It is a VISUALISER: each frame it copies the real arm's joint angles from
sdk_bridge.get_joint_positions() (TODO(SDK)) and places the beaker where the camera
sees it. Until the SDK is wired, the arm is drawn in its zero pose.
If MuJoCo or OpenGL is missing, status says why and the UI shows a placeholder.
Linux without a display: start with MUJOCO_GL=egl (NVIDIA/most GPUs) or MUJOCO_GL=osmesa.
"""
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
MODEL = HERE / "models" / "robotstudio_so101" / "rua_scene.xml"
JOINTS = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]


class Sim(threading.Thread):
    def __init__(self, bridge, beaker_cb=None, model=MODEL, size=(960, 720), fps=20):
        super().__init__(daemon=True)
        self.bridge, self.beaker_cb, self.model_path = bridge, beaker_cb, Path(model)
        self.size, self.period = size, 1.0 / fps
        self.status, self.message = "starting", ""
        self.mirroring, self.joint_msg = False, ""
        self.jpeg, self.seq = None, 0
        self.lock = threading.Lock()
        self.view = dict(azimuth=150.0, elevation=-25.0, distance=0.95, lookat=[0.15, 0.0, 0.08])
        self.running = True

    # --- camera control from the browser ---
    def orbit(self, dx, dy):
        with self.lock:
            self.view["azimuth"] -= dx * 0.3
            self.view["elevation"] = float(np.clip(self.view["elevation"] - dy * 0.3, -89, 5))

    def zoom(self, dz):
        with self.lock:
            self.view["distance"] = float(np.clip(self.view["distance"] * (1.0015 ** dz), 0.3, 3.0))

    def reset_view(self):
        with self.lock:
            self.view.update(azimuth=150.0, elevation=-25.0, distance=0.95, lookat=[0.15, 0.0, 0.08])

    def run(self):
        try:
            import mujoco
        except ImportError:
            self.status, self.message = "off", "MuJoCo not installed:  pip install mujoco"
            return
        try:
            m = mujoco.MjModel.from_xml_path(str(self.model_path))
            d = mujoco.MjData(m)
            w, h = self.size
            r = mujoco.Renderer(m, h, w)           # GL context lives in this thread
        except Exception as e:                      # noqa: BLE001 - show any GL/model error in the UI
            hint = {"win32": "Update the graphics driver, or start with --no-sim.",
                    "darwin": "Start with --no-sim to skip it."}.get(sys.platform, "Try MUJOCO_GL=egl or osmesa.")
            self.status, self.message = "error", f"MuJoCo could not start: {e}. {hint}"
            return
        qadr = [m.jnt_qposadr[m.joint(n).id] for n in JOINTS]
        mocap = m.body("beaker").mocapid[0]
        liq = m.geom("beaker_liquid").id
        liq_half = float(m.geom_size[liq][1])
        cam = mujoco.MjvCamera()
        self.status, self.message = "ok", ""
        while self.running:
            t0 = time.time()
            self._mirror_joints(d, qadr)
            b = self.beaker_cb() if self.beaker_cb else None
            if b:
                if b.get("x_m") is not None:
                    d.mocap_pos[mocap][:2] = (b["x_m"], b["y_m"])
                if b.get("frac") is not None:
                    hh = max(0.0005, 0.048 * float(np.clip(b["frac"], 0, 1)))
                    m.geom_size[liq][1] = hh
                    m.geom_pos[liq][2] = hh
                else:
                    m.geom_size[liq][1] = liq_half
                    m.geom_pos[liq][2] = liq_half
            mujoco.mj_forward(m, d)
            with self.lock:
                cam.azimuth, cam.elevation = self.view["azimuth"], self.view["elevation"]
                cam.distance, cam.lookat[:] = self.view["distance"], self.view["lookat"]
            r.update_scene(d, cam)
            img = r.render()[:, :, ::-1]
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                self.jpeg, self.seq = buf.tobytes(), self.seq + 1
            time.sleep(max(0.0, self.period - (time.time() - t0)))

    def _mirror_joints(self, d, qadr):
        try:
            q = self.bridge.get_joint_positions()
        except NotImplementedError as e:
            self.mirroring, self.joint_msg = False, str(e)
            return
        except Exception as e:                      # noqa: BLE001
            self.mirroring, self.joint_msg = False, f"get_joint_positions failed: {e}"
            return
        if isinstance(q, dict):
            q = [q.get(n, 0.0) for n in JOINTS]
        for a, v in zip(qadr, q):
            d.qpos[a] = float(v)
        self.mirroring, self.joint_msg = True, ""
