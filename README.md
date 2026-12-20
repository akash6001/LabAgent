# LabAgent

Pick a mode, set the target volume, press **Start**, and the SO-101 pours from one measuring cylinder into another until the phone reads the target level in the receiving cylinder. A phone beside the bench watches ArUco tags on the gripper and on each cylinder. LabAgent turns what the phone sees into small, simple instructions ("Move gripper 12 mm forward, 3 mm left", "Tilt gripper 70° right", "Set gripper opening 0.80") and sends each one through **Hebbian RUA's agent tools**: the same `run_job` tool RUA's own agent calls, inside a recorded RUA agent task, so RUA history shows every instruction. The page lists the latest ones under *Sent to RUA*.

**Stop** (top right) or **Esc** halts the arm where it is. Keep the physical cutoff within reach: a software stop can hold a tilted cylinder while liquid keeps flowing.

## How it works

1. **Calibrate** (once, and again if the phone moves). LabAgent walks you through it and only asks you to do something when a physical step is needed:
   1. Phone camera streaming.
   2. Arm enabled and holding. Enable it in the RUA viewer.
   3. Gripper tag 16 and cylinder tags 18 and 19 in view. The cylinders' upright angles are recorded.
   4. You confirm the space around the gripper is clear.
   5. The arm makes 8 small moves (±25 mm). From where tag 16 appears in each, LabAgent fits the camera-to-arm rotation and scale. It refuses a fit worse than 4 mm.
   6. You hold cylinder 1 upright between the open jaws, where they should close, and press Continue. This teaches the grasp offset.
2. **Run** a mode, for example *Pour cylinder 1 into cylinder 2*:
   1. Check that both cylinders are upright.
   2. Rise clear, move above the source, lower, and move in to grasp.
   3. Close, then make a 10 mm test lift. LabAgent stops if the cylinder doesn't rise with the jaws.
   4. Lift to carry height and move over the target, with the side offset set for the pour.
   5. Lower until the source's base is just above the target's rim.
   6. Pour in bursts: tilt, hold briefly, tilt back so the flow stops, let the surface settle for about 1 s, then read the target's level. Bursts get shorter as the level nears the target, and the tilt increases as the source empties. It stops within about 1 mL. The overshoot is saved (`.labagent/pour_memory.json`), so the next run stops slightly earlier.
   7. Return upright, carry the source back, lower it gently onto the bench, and only then open the gripper. It never just lets go.

   Each stage repeats *observe → compute the gap in the arm frame → one move* until the gap is under 4–5 mm.

**Safety limits**
- Every move is at most 25 mm.
- RUA previews every move first. Only RUA's verified joint solution is sent, so RUA's reach and joint limits always apply.
- A move that turns the joints too far, or would end more than 40 cm from the start, is refused.
- The run stops and the arm holds if:
  - a tag is lost or its readings jump;
  - the arm stops getting closer;
  - the grip or the test lift fails;
  - the source isn't upright after pouring;
  - you press Stop.

## Bench setup

- Tags are **20 mm**: tag 16 on the gripper, 18 on cylinder 1 and 19 on cylinder 2 (DICT_4X4_50). [tags.svg](http://127.0.0.1:8810/tags.svg) prints them at that size. If yours measure differently, set `tag_size_mm` in presets.json, since every depth reading depends on it.
- **Tag 16 goes high on the gripper body**, facing the phone. It must not cover a cylinder tag when the jaws close.
- **Tags 18 and 19 go near the top of the cylinders**, just under the rim and above where the jaws close, facing the phone. Keep tags flat on a stiff tab. The grasp point is taught during calibration, so it works wherever the tags sit, as long as both cylinders carry them at the same height.
- **Heights** (`bench` in presets.json, both measured from the tag centre): `tag_to_rim_mm` (up to the rim) and `tag_to_base_mm` (down to the cylinder's foot, which sits below the 0 mL line). Pouring holds the source's tag `tag_to_base_mm + tag_to_rim_mm + rim_clearance_mm` above the target's tag, so its base clears the rim.
- **Level box** (`bench.level` in presets.json, per cylinder, in mm on the cylinder, measured upward from the tag centre, so negative means below it): `zero_mm` is the height of the 0 mL line, `top_mm` is the top of the box (keep it above the highest level you'll pour to, because the top rows are the air reference), `half_width_mm` is half the box width (inside the glass), and `ml_per_mm` is the scale (for example 100 mL over 180 mm = 0.56). The box and the reading are drawn on the camera view; check them with water before a run. For clear water, set `"mode": "stripes"` and put a vertically striped card behind the cylinder.
- Stand the phone sideways to the bench at about cylinder height. It must see the gripper and both cylinders. Then don't move it: recalibrate if it moves.

## Run it

Use the same arm setup you already run: the teammate's `scripts/viewer.sh` and `scripts/console.sh`, which serve this page. RUA's Python SDK ships only for Linux and macOS, and its docs say Windows uses WSL2. If that setup already works on your PC, nothing new is needed.

**1. WSL (Ubuntu)**, first time. Use Git, [uv](https://docs.astral.sh/uv/), Node 24 and pnpm 12.16.1, and follow the [RUA Cloud quickstart](https://github.com/Hebbian-Robotics/rua/blob/main/docs/cloud-quickstart.md) for your assignment:

```bash
export UV_PROJECT_ENVIRONMENT=.venv314
uv sync --locked
export PATH="$PWD/.tools/bin:$PWD/.venv314/bin:$PATH"
rua auth login
python3 scripts/select_robot.py
bash scripts/viewer.sh          # RUA viewer: use it to Connect & Enable the motors
```

In a second WSL terminal:

```bash
bash scripts/console.sh         # LabAgent on http://127.0.0.1:8810
```

**2. Windows PowerShell**, the phone bridge. Install once, and make sure `openssl` is on PATH:

```powershell
Set-Location '\\wsl.localhost\Ubuntu\home\projects\LabAgent'
py -m pip install -r .\rua_web\requirements.txt
py .\rua_web\server.py --phone
```

Open the printed **PHONE CAMERA** link on the phone (same trusted Wi-Fi) and press Start. Frames are forwarded to LabAgent on port 8810. See [rua_web/README.md](rua_web/README.md).

**3. Browser (Windows):** open http://127.0.0.1:8810. Press **Start calibration** and follow the prompts. Then pick a mode and press **Start**.

**Try it without hardware:**

```bash
LABAGENT_SIM=1 uv run python -m uvicorn labagent.app:app --port 8810
```

This runs a simulated arm and a virtual side-view phone with real rendered tags.

## Modes and settings

Modes live in [labagent/presets.json](labagent/presets.json). To add one, copy an entry and change:
- `source` and `target` (tag IDs; the target needs a `bench.level` box);
- `target_ml` (the default target level, editable on the page before Start);
- `side_offset_mm` (how far to the side of the target the source starts, so the lip ends over it);
- `tilt_direction` (-1 tilts right).

The `pour` section holds the burst loop settings: start and maximum tilt, tilt step, burst lengths, settle time, the 1 mL tolerance and the burst limit.

The `bench` section holds the shared limits:
- tag IDs and sizes;
- step cap, alignment tolerance and speed;
- calibration move size;
- tag-to-rim and tag-to-base heights and rim clearance (they set the pour and carry heights);
- gripper open/close values and the held range;
- the camera delay used to skip frames taken mid-move.

Start with water over a tray and tune `side_offset_mm`, `tag_to_base_mm` and the `pour` tilts there.

Current values for the 50 mL cylinders: the 0 mL line is 147 mm below the tag centre and the 50 mL line is 35 mm below it, so `zero_mm` is -147, `ml_per_mm` is 50/112 = 0.446 and `top_mm` is -22 (above the 50 mL line, under the tag). The tag centre is 15 mm below the rim (`tag_to_rim_mm`) and 165 mm above the foot (`tag_to_base_mm`), so pouring holds the source tag 195 mm above the target tag.

## Run logs

Every press of **Start** writes one file to `.labagent/runs/<date-time>_<mode>.jsonl`, one JSON object per line:
- `start`: the mode, target mL, the calibration in use and the bench settings;
- `step` and `message`: progress, with times;
- `align`: each gap measured in the arm frame, plus the raw tag positions;
- `rua`: every instruction sent to RUA;
- `arm`: where the tool ended up after each move;
- `level`: each level reading, with its samples;
- `end`: done, error, or stopped, with the reason.

## Tests

```bash
uv run --locked python -m pytest -q
```

`tests/test_auto.py` runs calibration and a full pour to a target volume on the simulated bench, with real ArUco rendering, detection and level reading. It also covers tag loss, jumping readings, Stop and the API.
