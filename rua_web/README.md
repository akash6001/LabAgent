# RUA web interface

The SO-101 workspace pairs a **read-only 3D RUA scene** with **live camera overlays**
and **beaker measurements**. Use the LabAgent link for voice control.

Use a laptop or phone camera to keep the beaker visible throughout a supervised pickup attempt.
The camera and measurements run on the Python web server even if LabAgent is offline.

Viewing the feed requires no calibration. Treat uncalibrated images as qualitative observations. They cannot verify a grip, a delivered volume or a successful transfer.

Missing pieces don't stop it. With no camera, no MuJoCo or no SDK, each pane shows a placeholder
saying what's missing, and a camera that gets plugged in later is picked up automatically within a few seconds.

## Windows phone camera with LabAgent in WSL

Start `bash scripts/viewer.sh` and `bash scripts/console.sh` in separate WSL terminals from the project root. In Windows PowerShell, use the same checkout.

```powershell
Set-Location '\\wsl.localhost\Ubuntu\home\projects\LabAgent'
py -m pip install opencv-python numpy pyyaml cryptography
py .\rua_web\server.py --phone
```

On trusted Wi-Fi, open the printed **PHONE CAMERA** link on the phone and press **Start**. With `--phone` the server automatically forwards raw phone frames to the local LabAgent console. No separate forwarding process is needed. Open [Bench](http://127.0.0.1:8810/?camera=wrist) or **3D arm** to see both cameras. **Compare views** sends fresh wrist and phone images to Astra and records the comparison in the notebook without motion.

Selecting **Start voice control** sends audio and combined camera video to GPT-Live 1.2. Spoken commands can move the arm directly. LabAgent gives a short spoken reply and displays the result. A requested pickup uses live wrist video and an available phone reference still in Astra. See [voice control](../docs/live.md).

## Standalone local camera

### Windows (PowerShell)
Run the phone server in PowerShell for direct webcam and Wi-Fi access. It uses port 8000 alongside the WSL console on port 8810.

```powershell
cd LabAgent
py -3.12 -m venv rua_web\.venv                 # Python 3.10-3.13 (python.org installer); `py -0` lists them
rua_web\.venv\Scripts\Activate.ps1             # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install -r rua_web\requirements.txt
python rua_web\server.py                        # then open http://localhost:8000
```
Next time, only the last command is needed (after `rua_web\.venv\Scripts\Activate.ps1`).

- **Phone camera:** run `python rua_web\server.py --phone`. Use a trusted shared network that allows inbound TCP traffic to this Python process on port 8000.
- **Laptop camera:** `python rua_web\server.py --list-cams` shows the camera numbers; then use `--cam 1` and so on. If none are found,
  allow camera access for desktop apps (Settings > Privacy & security > Camera) and close Teams, Zoom or the Camera app.
- **MuJoCo pane fails** (old graphics driver): update the driver, or add `--no-sim`. If `pip install mujoco` fails,
  use Python 3.12 or 3.13 for the venv.
- **Demo without hardware:** `python rua_web\test_level.py --demo demo.mp4`, then `python rua_web\server.py --cam demo.mp4`.

### macOS / Linux
```bash
cd LabAgent
python3 -m venv rua_web/.venv && source rua_web/.venv/bin/activate
python -m pip install -r rua_web/requirements.txt
python rua_web/server.py                      # then open http://localhost:8000
```

All commands below are written as `python rua_web/...`. With the venv active they work as they are in PowerShell
and in macOS/Linux shells (forward slashes are fine on Windows).

This uses camera 0 of the computer it runs on.

### Live RUA scene

`bash scripts/viewer.sh` builds the shared browser module automatically. To rebuild it
separately, use `bash scripts/build-scene.sh` from the repository root. Keep the local RUA viewer
and the LabAgent console running as described in the [project README](../README.md).
Then run `python3 rua_web/server.py --phone` to use a phone as the external camera.
Open the dashboard at [https://localhost:8000](https://localhost:8000) on the computer
and the private send link printed by the server on the phone.

Drag to orbit and scroll or pinch to zoom. **Reset view** only resets the viewpoint.
**Scene details** shows measured joint angles. If feedback expires the pose disappears
and the scene waits for a fresh sample. The phone server reads display data and SO-101
geometry from LabAgent on loopback port 8810. Its relay accepts only GET requests
for those resources and keeps the normal access key check.

Phone mode always uses the physical scene. Other modes also use it when the scene bundle
exists or `--no-sim` is supplied. A standalone installation without the bundle can still
use the legacy MuJoCo pane for non-phone cameras.

### Choose the scene camera
Put it on a stand or tripod looking at the arm, the beaker and the table, ideally from the side at beaker height,
so the liquid level is visible. Then don't move it.

| camera | command |
|---|---|
| **laptop webcam / USB camera** on the computer running the server | `python rua_web/server.py` (`--cam 1` etc.; `--list-cams` shows which index is which) |
| **iPhone + Mac** (Continuity Camera: same Apple ID, Wi-Fi + Bluetooth on) | it appears as a camera index: `--list-cams`, then `--cam N`. No app needed |
| **any phone, no app** (its browser) | `python rua_web/server.py --phone`, then open the printed `https://…/send?key=…` address on the phone, accept the certificate warning, press **Start** |
| **phone with an IP-camera app** (e.g. "IP Webcam" on Android) | `python rua_web/server.py --cam http://PHONE-IP:8080/video` (use the URL the app shows) |

For `--phone`, the phone and the computer must be on the same Wi-Fi. If the venue Wi-Fi blocks devices from reaching
each other, put both on a phone hotspot. The phone server uses HTTPS with a self-signed certificate created
by the `cryptography` package or OpenSSL. Share only the **PHONE CAMERA** link. It allows camera uploads.
Keep the separate dashboard key private. The laptop can access the dashboard on localhost.

Other options:

| option | |
|---|---|
| `--level-cam 1` | a second camera just for the beaker (default: the scene camera does both) |
| `--cam demo.mp4` | a video or image file instead of a camera |
| `--cam sdk` | the arm's own camera via `sdk_bridge.get_sdk_frame()`: not useful for the scene once the beaker is grabbed |
| `--port 8080` | another port |
| `--host 0.0.0.0` | let other laptops open the UI (key required, see above); add `--https` for phone cameras |
| `--no-sim` | skip MuJoCo |

No hardware? Make a demo video of a draining beaker with ArUco tag 7 on it and run the UI on it:
```bash
python rua_web/test_level.py --demo demo.mp4 [--stripes]     # box: x 428-532, y 220-600; ml top 100
python rua_web/server.py --cam demo.mp4
```

If the simulation pane says MuJoCo could not start on Linux, try one of these:
`MUJOCO_GL=egl python rua_web/server.py`, then `MUJOCO_GL=osmesa …`, then `MUJOCO_GL=glfw …` (with a desktop session).
On Windows: update the graphics driver or use `--no-sim`.
macOS needs nothing extra.

## The workflow (Stage panel)

Each stage logs tries with **✓ success / ✗ fail**. Five successes in a row count as **consistent**, and the panel then
suggests the next stage. Everything is saved in `rua_web/data/` (`session.json`, `settings.json`, `measurements.csv`).

1. **Pick up the beaker.** Prompt the agent, then log the result.
2. **Pour.** Same, once stage 1 is consistent.
3. **Measure levels.** The scene camera needs a side view of the beaker.
   - Click **Draw beaker box** and drag over the *inside* of the beaker:
     - the bottom edge goes on the inner bottom (`ml at box bottom`, 0 by default);
     - the top edge goes on a mark whose volume you know (`ml at box top`, set it under *Beaker box settings*), above the highest level.
   - **Initial level** before pouring, **Final level** after. It takes the median of about 1.5 s of frames. *Poured* = initial − final.
   - Type the volume measured another way (measuring cylinder or scale) into *true ml* before clicking. The panel then shows the
     error per detection mode, which tells you whether stage 4 is needed.
4. **Striped background.** Tape a black-and-white card with **vertical** stripes (about 3–5 mm) behind the beaker.
   Selecting stage 4 switches the detector to *stripes*. A filled beaker acts as a lens and flips the stripes, so this works
   for clear water too, where plain mode reports "no clear level" instead of guessing.

**Tilt.** Stick an ArUco DICT_4X4_50 tag on the beaker (print one with `python camera_calibration/table_map.py markers`).
Enter its id under *Beaker box settings*, then draw the box while the tag is visible. The box then follows the beaker, the
tilt panel shows the tag's rotation since the box was drawn, and levels taken while tilted more than 4° are flagged as unreliable.

## Overlays on the camera stream
- **ArUco tags:** outline and id.
- **level:** the beaker box (yellow), the detected liquid line (cyan, orange when unreliable) and its ml value.
- **tilt:** the beaker tag's angle.
- **plain / stripes:** switches the level detector.

## What still needs the teammate's SDK

Everything the SDK provides goes through `camera_calibration/sdk_bridge.py` (search for `TODO(SDK)`):

| stub | used for | until it's filled in |
|---|---|---|
| `get_joint_positions()` | the MuJoCo pane mirrors the real arm | arm drawn in its zero pose; pane says "not mirroring" |
| `run_agent(prompt, context, log)` | the prompt bar | log says "Agent not connected yet" |
| `stop_arm()` | the **STOP** button | **STOP does nothing to the arm and says so: use the hardware e-stop / power switch** |
| `get_sdk_frame()` | `--cam sdk` (arm camera; the scene uses a laptop/phone camera instead) | camera pane shows the TODO |
| `move_tip_to(x, y, z, yaw)` | optional; not used by the UI (the RUA does the picking) | raises NotImplementedError |

`run_agent` gets `context` = the current stage, the beaker level and tilt, and the visible tags (image pixels).
Agent tools can call `sdk_bridge.measure_level()` and `sdk_bridge.visible_tags()` for the live results.

## Files
| | |
|---|---|
| `server.py` | HTTP server, camera pipelines (CV + overlays → MJPEG), stages, measurements, agent calls |
| `level.py` | beaker box, liquid level (plain / stripes), tilt from the beaker tag |
| `sim.py` | MuJoCo offscreen renderer; mirrors joints; beaker position and fill follow the camera |
| `static/` | the page (plain HTML/CSS/JS); `send.html` = phone camera page |
| `models/robotstudio_so101/` | SO-101 MJCF from MuJoCo Menagerie (Apache-2.0, see its LICENSE) + `rua_scene.xml` (table, beaker) |
| `test_level.py` | synthetic level/tilt tests and the demo video maker |
