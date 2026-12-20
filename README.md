# LabAgent

Direct a physical SO-101 by voice, check its feedback and keep a local lab notebook. The demo uses household vinegar and baking soda in an open cup. It shows which handling steps could be performed remotely. It cannot establish that the apparatus is suitable for hazardous materials.

The browser connects to the robot’s LiveKit wrist camera through Hebbian RUA Cloud. GPT-Live 1.2 receives spoken instructions and video over WebRTC. GPT-6.3 Astra handles robot decisions in Fast mode, including RUA tool calls and image interpretation. **Spoken motion requests take effect directly without a second confirmation.** Feedback appears on screen without spoken replies. Python checks each requested action against fresh feedback and records its outcome.

## Try it at the bench

1. Open the [LabAgent console](http://127.0.0.1:8810/?camera=wrist) and check **Live** and the feedback age. Check that the wrist video is current. If the motors are disabled, use **Connect & Enable** in the [RUA viewer](http://127.0.0.1:8793/) only after inspecting the physical workspace. You need an assigned, calibrated SO-101 and a verified hardware cutoff.
2. Select **Start silent control**. Ask “Where is the gripper?” and “Preview a move 10 millimeters higher.” Check the result against the [official viewer](http://127.0.0.1:8793/). A preview sends no motor command.
3. For an empty-arm test, leave only one operator in control. Check the entire path and surroundings in person. With an empty gripper, say “Move up 20 millimeters.” A verified request starts immediately.
4. For other bounded steps, describe a specific motion. Say “Preview” to check a target without executing it. See the [RUA tool guide](docs/native.md) for the limits on jobs, gripper movement and rehoming.
5. For the repeatable pour, follow the [teaching guide](docs/arm.md). Record measured poses under **Setup** with an empty tube. Validate with empty labware and then water over a spill tray. The arm does not know the amount in the tube. Use only the quantity you have tested, and never seal a reacting vessel.
6. Open **New trial**. Enter the operator-prepared baking soda mass if known. With the taught path verified, the area clear and voice connected, say “Neutralise the acid.” This is a name for the taught pouring sequence. Completion does not establish pH.
7. Select **Save observation** or say “Observe the reaction” to save an image. Add observations in **Notebook**. Say “Generate a report” and open the saved report to download the Markdown, comparison graph and supporting images as a ZIP. Select **End silent control** when done.

### Two cameras and the 3D arm

Open [3D arm](http://127.0.0.1:8810/#scene) to orbit the measured arm pose. **Scene details** shows joint readings. **Reset view** changes only the viewpoint. The pose disappears when telemetry expires.

**Bench** and **3D arm** show the optional phone view alongside the wrist camera. **Compare views** sends a fresh pair to Astra for visual inspection and saves the images and observation in the notebook without moving the arm. Both views are uncalibrated. Check distances, grip and liquid levels independently.

### Lab notebook and graph

Open the [notebook](http://127.0.0.1:8810/#notebook) to create or edit a trial. Record the volume of vinegar actually delivered in mL and the number of visible bubbles counted during the first 10 seconds after contact. Use the same counting method and camera view for each comparison. If foam hides the bubbles, leave the count blank. A measured zero is valid. LabAgent does not turn pixel changes into bubble counts.

With voice connected, you can also dictate a pair of observed measurements, for example “Record 20 mL of vinegar and 15 bubbles in ten seconds.” The scatter plot at the end of the notebook updates as you edit. Each point selects its trial. Only active trials with both measurements appear. You can archive or restore trials and add, edit or delete observations. Original controller events and saved reports stay intact. Each new report includes the comparison table and a snapshot of the graph.

### Single-cylinder pickup

With a supervised, empty, fully open gripper, the active recorded viewer session and the LiveKit wrist feed, “Grab the measuring cylinder” requests a single pickup from the RUA viewer using GPT-6.3 Astra Fast. Astra uses live wrist video with a phone reference image when available at pickup. This is a separate operation from the taught pour. It requests a 10 mm test lift and a hold. Verify the actual grip in person before any further action. Never start a pickup or the taught pick-and-pour while holding a vessel.

**The red Stop button, Escape key and spoken stop apply to LabAgent.** They cannot guarantee a physical stop. The arm can hold a tilted vessel while liquid continues flowing. Keep an independent cutoff accessible. Never rely on the wrist camera to see the entire workspace. Do not run a second agent or manual motion in the viewer at the same time.

## Set up in WSL2

Use Ubuntu with Git, [uv](https://docs.astral.sh/uv/), Node 24 and pnpm 12.16.1. Use the [official RUA Cloud quickstart](https://github.com/Hebbian-Robotics/rua/blob/main/docs/cloud-quickstart.md) for your organizer's assignment. The Python release used here needs Python 3.14. Run from the repository root.

```bash
export UV_PROJECT_ENVIRONMENT=.venv314
uv sync --locked
export PATH="$PWD/.tools/bin:$PWD/.venv314/bin:$PATH"
rua auth login
rua arms robots
python3 scripts/select_robot.py
bash scripts/viewer.sh
```

The helper requires a unique robot or an explicit `--robot ID`. The viewer script supplies the pinned LiveKit browser library and builds the shared RUA scene with `scripts/build-scene.sh`. Keep the viewer terminal running. On this event workstation the helper also finds the project-local tools in `.tools`.

In a second terminal, put `OPENAI_API_KEY` in a private `.env` in the project root. Use [.env.example](.env.example) for names. Omit empty RUA settings when using `.labagent/robot.env`. Never put a token in the browser. Start one console process.

```bash
bash scripts/console.sh
```

For a background service on a WSL installation with systemd running, use `bash scripts/keep-connected.sh` in place of the foreground command. Check it with `systemctl --user status labagent-bench` and stop it when idle with `systemctl --user stop labagent-bench`. It runs within the current WSL user session. Start it again after shutting down WSL.

### Optional phone camera from Windows

Keep both WSL services running. From Windows PowerShell on this workstation, use the same checkout. Install the Python dependencies once and ensure `openssl` is on PATH for the HTTPS certificate.

```powershell
Set-Location '\\wsl.localhost\Ubuntu\home\projects\LabAgent'
py -m pip install -r .\rua_web\requirements.txt
py .\rua_web\server.py --phone
```

On the same trusted Wi-Fi, open the printed private **PHONE CAMERA** link on the phone and press **Start**. The server automatically forwards camera frames to LabAgent on loopback port 8810. Check both views before starting silent control. See the [camera guide](rua_web/README.md).

### If feedback drops

- The local service keeps a read-only arm subscription without a browser. It renews the SDK connection on failure with delays of 1, 2, 4, 8 and then 15 seconds. This does not enable motors or take control. A supervisor must address hardware or cloud outages.
- The browser retries a previously active wrist feed with fresh media grants. When a call ends, select **Start silent control** again. A login revocation requires a new `rua auth login`.
- A stale or uncertain result blocks motion. Never assume a missing reply means nothing moved. Review the actual gripper, vessel and position before deciding on any new instruction. Reconnection never replays a job.
- If a job reports a limited pose, check measured coordinates as well as the solver's preview. A completed motor command can still miss its target.

### Camera and measurement limits

The wrist view is the default. A fixed USB camera can be selected instead in **Setup**. Only that stationary view can use the [ArUco reference, cylinder reading and reaction change metrics](docs/vision.md). The optional image analysis needs calibration and repeated physical validation. Pixel change cannot identify a chemical or measure gas production. The first pour follows a fixed path with an operator-prepared quantity. There is no automatic volume top-up.

### Privacy and scope

LabAgent serves loopback only. The optional phone server listens on the LAN. Keep it on a trusted network, use one console tab and keep the bench in direct sight. The notebook stores transcripts, event details, evidence images and reports under the ignored `.labagent` folder. The browser receives a LiveKit media grant, while RUA and OpenAI account credentials stay on the server. The console requests a [recorded RUA session](https://github.com/Hebbian-Robotics/rua/blob/main/docs/sessions.md#record-the-session) for each motion. RUA Cloud stores the recording separately from the local notebook. Starting silent control shares microphone audio and camera video with GPT-Live 1.2, combining wrist and phone views when both are available. Visual requests and viewer pickups send imagery to Astra. Voice and Fast mode requests incur separate usage charges. See [voice controls](docs/live.md).

### Verification

```bash
export UV_PROJECT_ENVIRONMENT=.venv314
uv run --locked python -m pytest -q
uv run --locked ruff check labagent tests scripts
for file in static/*.js; do node --check "$file"; done
```

Automated checks use isolated fixtures. They do not drive a live robot. A physical run requires local teaching, calibration, supervision and a clear bench.

[Event checklist, demo shot list and post drafts](docs/submission.md)
