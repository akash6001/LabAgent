# RUA web interface

One page for the SO-101 lab arm: **MuJoCo view** (left), **live camera with CV overlays** and
**measurement panels** (right), **agent prompt** (bottom).

The camera stream is a **laptop or phone camera watching the scene**, not the arm's own camera.
The arm's camera is mounted on the arm, so it can't see the beaker once it has been grabbed. It is served by one Python process using the
standard library's HTTP server, with no Flask and no Node.

No camera calibration is needed: the RUA does the picking itself, and this page only watches (tags, tilt, liquid level).

Missing pieces don't stop it. With no camera, no MuJoCo or no SDK, each pane shows a placeholder
saying what's missing, and a camera that gets plugged in later is picked up automatically within a few seconds.

## Run it on the RUA computer

### Windows (PowerShell)
Run it in **Windows PowerShell, not WSL**. WSL can't see the laptop's webcam, and a phone can't reach a server inside
WSL without extra port forwarding. It can run next to the LabAgent console from WSL, which uses port 8810; this uses 8000.

```powershell
cd LabAgent
py -3.12 -m venv rua_web\.venv                 # Python 3.10-3.13 (python.org installer); `py -0` lists them
rua_web\.venv\Scripts\Activate.ps1             # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install -r rua_web\requirements.txt
python rua_web\server.py                        # then open http://localhost:8000
```
Next time, only the last command is needed (after `rua_web\.venv\Scripts\Activate.ps1`).

- **Phone camera:** run `python rua_web\server.py --phone`. The first time, Windows Firewall asks whether Python may accept
  connections: allow **Private networks**. If the Wi-Fi is marked *Public*, the phone can't connect. Either set the network
  to Private (Settings > Network & internet > Wi-Fi > the network > Private), or use a phone hotspot.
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

That's the only start command. It uses camera 0 of the computer it runs on.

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
each other, put both on a phone hotspot. `--phone` is the same as `--cam browser --host 0.0.0.0 --https`.
Phones only give a web page the camera over HTTPS, so the server makes a self-signed certificate (with the
`cryptography` package from requirements.txt, or the `openssl` command), and that's why the warning appears. Once the server is reachable from other devices, it prints an
**access key** inside the URL. Only links with the key work from other devices; the computer itself needs no key. Anyone
with the link can drive the arm, so share it only with the team.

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
