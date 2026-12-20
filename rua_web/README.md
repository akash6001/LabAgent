# RUA web interface

One page for the SO-101 lab arm: **MuJoCo view** (left), **live camera with CV overlays** and
**measurement panels** (right), **agent prompt** (bottom). It is served by one Python process using the
standard library's HTTP server, with no Flask and no Node.

Missing pieces don't stop it. With no camera, no MuJoCo, no calibration or no SDK, each pane shows a placeholder
saying what's missing, and a camera that gets plugged in later is picked up automatically within a few seconds.

## Run it on the RUA computer

```bash
cd LabAgent                                   # the repo: rua_web/ next to camera_calibration/
python3 -m pip install -r rua_web/requirements.txt
python3 rua_web/server.py                     # then open http://localhost:8000
```

That's the only start command. Useful options:

| option | |
|---|---|
| `--cam 1` | another camera index (`--cam 0` is the default) |
| `--level-cam 2` | a second camera looking at the beaker from the SIDE (the overhead camera can't see a liquid level) |
| `--cam sdk` | frames from `sdk_bridge.get_sdk_frame()` once the SDK owns the camera |
| `--cam demo.mp4` | a video or image file instead of a camera |
| `--port 8080` | another port |
| `--host 0.0.0.0` | let other laptops open it. **There's no password and the page can drive the arm**, so use it only on a trusted network |
| `--no-sim` | skip MuJoCo |

No hardware? Make a demo video of a draining beaker with ArUco tag 7 on it and run the UI on it:
```bash
python3 rua_web/test_level.py --demo demo.mp4 [--stripes]     # box: x 428-532, y 220-600; ml top 100
python3 rua_web/server.py --cam demo.mp4
```

If the simulation pane says MuJoCo could not start on Linux, try one of these:
`MUJOCO_GL=egl python3 rua_web/server.py`, then `MUJOCO_GL=osmesa …`, then `MUJOCO_GL=glfw …` (with a desktop session).
macOS needs nothing extra.

## The workflow (Stage panel)

Each stage logs tries with **✓ success / ✗ fail**. Five successes in a row count as **consistent**, and the panel then
suggests the next stage. Everything is saved in `rua_web/data/` (`session.json`, `settings.json`, `measurements.csv`).

1. **Pick up the beaker.** Prompt the agent, then log the result.
2. **Pour.** Same, once stage 1 is consistent.
3. **Measure levels.** You need a side view of the beaker.
   - Click **Draw beaker box** and drag over the *inside* of the beaker:
     - the bottom edge goes on the inner bottom (`ml at box bottom`, 0 by default);
     - the top edge goes on a mark whose volume you know (`ml at box top`, set it under *Beaker box settings*), above the highest level.
   - **Initial level** before pouring, **Final level** after. It takes the median of about 1.5 s of frames. *Poured* = initial − final.
   - Type the volume measured another way (measuring cylinder or scale) into *true ml* before clicking. The panel then shows the
     error per detection mode, which tells you whether stage 4 is needed.
4. **Striped background.** Tape a black-and-white card with **vertical** stripes (about 3–5 mm) behind the beaker.
   Selecting stage 4 switches the detector to *stripes*. A filled beaker acts as a lens and flips the stripes, so this works
   for clear water too, where plain mode reports "no clear level" instead of guessing.

**Tilt.** Stick an ArUco DICT_4X4_50 tag on the beaker (print one with `python3 camera_calibration/table_map.py markers`).
Enter its id under *Beaker box settings*, then draw the box while the tag is visible. The box then follows the beaker, the
tilt panel shows the tag's rotation since the box was drawn, and levels taken while tilted more than 4° are flagged as unreliable.

## Overlays on the camera stream
- **ArUco tags:** outline and id. Once the camera is calibrated and mapped, they also show the arm-frame x, y and angle
  (`camera_calibration/README.md`: `cam_calib.py` then `table_map.py record`).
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
| `get_sdk_frame()` | `--cam sdk` | camera pane shows the TODO |
| `move_tip_to(x, y, z, yaw)` | agent tools (`move_tip_to_tag`) | raises NotImplementedError |

`run_agent` gets `context` = the current stage, the beaker level and tilt, and the visible tags. Agent tools can call
`sdk_bridge.find_tags()`, `locate_tag(id)`, `pixel_to_arm(u, v)` and `measure_level()`. They share the web server's camera,
so it is opened only once.

## Files
| | |
|---|---|
| `server.py` | HTTP server, camera pipelines (CV + overlays → MJPEG), stages, measurements, agent calls |
| `level.py` | beaker box, liquid level (plain / stripes), tilt from the beaker tag |
| `sim.py` | MuJoCo offscreen renderer; mirrors joints; beaker position and fill follow the camera |
| `static/` | the page (plain HTML/CSS/JS) |
| `models/robotstudio_so101/` | SO-101 MJCF from MuJoCo Menagerie (Apache-2.0, see its LICENSE) + `rua_scene.xml` (table, beaker) |
| `test_level.py` | synthetic level/tilt tests and the demo video maker |
