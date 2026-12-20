# SO-101 camera calibration + table mapping

> **Optional, not part of the current workflow.** The web UI (`rua_web/`) uses a phone or laptop camera with no
> calibration, and the RUA does the picking itself. This folder also holds helpers the UI imports
> (`vision.detect_aruco`, `camera.py`, `sdk_bridge.py`), so keep it next to `rua_web/`.

USB camera -> lens calibration -> ArUco tags on the table -> pixel to arm base-frame x, y.
Logic ported from `CDE1302_UAV_Group_3/tools/camera_calibration` (serial XIAO reader replaced by OpenCV `VideoCapture`).

Camera: a laptop/USB camera (`--cam N`; `python camera.py` lists them) or a phone IP-camera app
(`--cam http://PHONE-IP:8080/video`), fixed on a stand. Not the arm's own camera: it moves with the arm.

Needs: `pip install opencv-python numpy pyyaml` (OpenCV 4.7+ for the `ArucoDetector` API).
On macOS, allow camera access for your terminal (System Settings > Privacy & Security > Camera).

## At the venue, in this order

```bash
python test_synthetic.py                 # 0. sanity check, no hardware: must end "ALL OK"

python cam_calib.py --make-board         # 1. checkerboard_9x6_25mm.png  -> print at 100 %, tape flat on card
python table_map.py markers              #    markers_4x4_50.png (ids 0-7, 40 mm) -> print at 100 %
                                         #    MEASURE a printed square with a ruler

python cam_calib.py --square 0.025       # 2. lens calibration (square in METRES; --cam 1 / --cam http://... for another camera)
                                         #    -> calib_cam.yaml
```
Step 2: move the board, HOLD IT STILL until the picture flashes. Cover near/far, all corners,
tilted both ways left/right and up/down; the bottom line lists what is missing. It calibrates by
itself when done (or `c`). `u` undo, Esc quit. Aim for under 0.5 px error and no WARNING lines.
Redo from saved shots without the camera: `python cam_calib.py --square 0.025 --load calib_cam_shots.npz`.

**Then mount the camera for good.** Don't move it, zoom it or refocus it after step 3, or redo step 3.
Keep the resolution the same as in step 2 (default 1280x720; pass `--width/--height` to change).

```bash
python table_map.py record               # 3. tags -> arm x, y  -> table_points.yaml, table_map.yaml
python table_map.py check                # 4. live check: each tag shows arm x, y and its error in mm
python sdk_bridge.py                     # 5. prints what the agent's tools will get (JSON)
```
Step 3: tape 6 or more tags (at least 4) flat, spread over the whole work area. Move the arm out of view and press SPACE.
Then for each tag the terminal asks for x y: jog the gripper TIP onto the tag's CENTRE (touching
the table), type the arm's base-frame x y (mm; `--unit m` if the arm reports metres). Enter skips a tag.
It prints the fit error and the **leave-one-out error in mm** (the honest accuracy for a new point).
Mistyped a number? Edit `table_points.yaml`, then `python table_map.py fit`.
Step 4: click anywhere in the window to print that pixel's arm x, y; `p` prints all tags.

## For the agent

```python
from vision import Vision
v = Vision()                    # loads calib_cam.yaml + table_map.yaml, opens camera 0
v.tags()                        # [{'id': 3, 'x': 215.2, 'y': -40.1, 'angle_deg': 31.0, 'u':..., 'v':...}, ...]
v.tag(3)                        # one tag or None
v.pixel_to_arm(u, v)            # any raw pixel -> (x, y) on the table
v.grab()                        # the newest frame
Vision(source=my_get_frame)     # frames from elsewhere (a callable returning a BGR image)
```
`angle_deg` is the direction of the tag's top edge (left to right) in the arm frame: 0 = +x, 90 = +y.
x, y are on the table plane: the top of a tall object maps a bit further from the camera than it is.

`sdk_bridge.py` is the one place for the robot SDK: two **TODO(SDK) stubs**, `get_sdk_frame()` and
`move_tip_to(x, y, z, yaw_deg)`, plus ready tools `find_tags()`, `locate_tag(id)`, `pixel_to_arm(u, v)`,
`move_tip_to_tag(id, z)`. If the SDK opens the camera itself, set `USE_SDK_CAMERA = True` there,
because only one program can hold a USB camera at a time.

## Files
| file | what |
|---|---|
| `cam_calib.py` | checkerboard calibration, auto-capture, coverage checklist, robust recalibration, `--make-board` |
| `camera.py` | OpenCV camera reader thread (latest frame only) |
| `table_map.py` | `markers` / `record` / `fit` / `check` for the ArUco DICT_4X4_50 table homography |
| `vision.py` | importable module: calibration, tags, pixel -> arm |
| `sdk_bridge.py` | SDK stubs + agent tool functions |
| `test_synthetic.py` | rendered-camera test of the whole chain |

## Web interface
`rua_web/` (next to this folder in the LabAgent repo) is the browser UI: MuJoCo view, this camera with tag and
beaker-level overlays, the pick-up / pour / measure stages and the agent prompt. See `rua_web/README.md`.
