# LabAgent

Pick a mode, press **Start**, and the SO-101 pours from one measuring cylinder into another. A phone beside the bench watches ArUco tags on the gripper and on each cylinder. LabAgent turns what the phone sees into small, simple arm moves (straight tool moves, one wrist roll, the gripper) and sends them through the RUA SDK. It never sends free-text tasks to an agent.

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
   5. Lower to pour height, tilt the wrist, wait, and return upright.
   6. Carry the source back, set it down, release, and back away.

   Each stage repeats *observe → compute the gap in the arm frame → one move* until the gap is under 3–4 mm.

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

- Print [tags.svg](http://127.0.0.1:8810/tags.svg) at 100% and check that each black square is **30 mm**. The sheet has tag 16 (gripper) and tags 18 and 19 (cylinders).
- **Tag 16 goes high on the gripper body**, facing the phone. It must not cover a cylinder tag when the jaws close.
- **Tags 18 and 19 go low on the cylinders**, below where the jaws close, facing the phone. Keep tags flat on a stiff tab.
- Stand the phone sideways to the bench at about cylinder height. It must see the gripper and both cylinders. Then don't move it: recalibrate if it moves.

## Run it

The RUA SDK only ships for Linux and macOS, so on a Windows PC the arm server runs in WSL2. The browser and the phone bridge run on Windows.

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
- `source` and `target` (tag IDs);
- `pour_height_mm` (source tag above target tag while pouring);
- `side_offset_mm` (how far to the side of the target the source starts, so the lip ends over it);
- `tilt_deg` (wrist roll; negative tilts right);
- `pour_seconds` and `return_source`.

The `bench` section holds the shared limits:
- tag IDs and sizes;
- step cap, alignment tolerance and speed;
- calibration move size;
- carry height;
- gripper open/close values and the held range;
- the camera delay used to skip frames taken mid-move.

Start with water over a tray and tune `pour_height_mm`, `side_offset_mm` and `tilt_deg` there.

## Tests

```bash
uv run --locked python -m pytest -q
```

`tests/test_auto.py` runs calibration and both phases of a pour on the simulated bench, with real ArUco rendering and detection. It also covers tag loss, jumping readings, Stop and the API.
