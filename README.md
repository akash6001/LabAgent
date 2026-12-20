# LabAgent

Direct a physical SO-101 by voice or text, watch measured arm feedback and keep a local lab notebook. LabAgent explores remote handling with empty vessels and a separately taught household vinegar and baking soda demonstration. Suitability for hazardous materials has not been established.

GPT-Live 1.2 handles two-way voice and camera video. For a physical task, LabAgent passes the operator’s instruction to GPT-6.3 Astra in the Hebbian RUA viewer. Astra can use wrist observations, arm feedback, pose previews and multiple RUA jobs to work through one request. **Sending a command or speaking a motion request can move the arm without a second confirmation.**

## Try it at the bench

1. Start the [WSL services](#set-up-in-wsl2). Open [Bench](http://127.0.0.1:8810/?camera=wrist) and the [RUA viewer](http://127.0.0.1:8793/viewer/). Verify the assigned SO-101, its calibration, clear workspace and independent physical cutoff. Keep one operator in control. Enable the arm only after the physical checks. Viewer tasks require a matching active recorded session, current wrist video and a stationary, enabled arm.
2. Check **Live feed** and **Arm feedback**. The 3D arm on Bench follows measured joints. Drag to orbit or use **Reset view** to reset the viewpoint. The pose disappears when its measurements expire. Check the actual workspace for clearance.
3. With the [optional phone camera](#optional-phone-camera-from-windows), **Compare views** sends fresh wrist and phone images to Astra and records the comparison in the notebook without requesting motion. During a viewer task, Astra gets current wrist observations and the latest available phone still, labeled with its age since receipt. Bench retains the last image during network interruptions. Neither view is calibrated for distance or volume.
4. Select **Start voice control** and ask “What is the arm status?” GPT-Live gives a brief spoken reply. Or use the **Command terminal** and press Enter or the arrow to send one instruction directly to the viewer without a microphone. See [voice and typed commands](docs/live.md).
5. For a supervised dry rehearsal, describe the intended result, such as “Pick up the empty source cylinder, lift it slightly and hold it upright.” Include any required limits. Astra can choose unspecified distances and angles. No list of individual joint movements is required.
6. Watch **Procedure** for the current or most recent viewer task and tool results. Inspect the physical arm and vessel before proceeding. A completed viewer task alone cannot confirm a secure grip, a lift or a pour. Select **End voice control** when finished.

### Beaker level and tilt (phone camera)

The **Beaker · phone camera** panel on the Bench reads the liquid level and tilt from the phone view. It only reads frames and never moves the arm or changes the motion interlocks.

1. Stand the phone so it sees the beaker from the side, level with the liquid. Optionally stick marker 5 on the beaker, clear of the gripper, so the box follows the beaker and tilt is measured.
2. Select **Draw beaker box** and drag over the inside of the beaker on the phone view. Put the bottom edge on the inner bottom and the top edge on a known mark above the liquid. Under **Level settings**, enter the mL at both edges (default 0 and 100).
3. Keep the beaker upright and still. **Measure initial** and **Measure final** take the median over 1.5 s. Each saves a **Level** entry with the phone image to the notebook. They also append a row to `.labagent/beaker_measurements.csv`. **Poured** is initial minus final. Readings tilted more than 4° are refused.
4. **Stages** tracks the workflow: pick up, pour, initial and final level, then a striped background. Mark each attempt with **Trial worked** or **Trial failed**. A stage shows **Consistent** after five successes in a row. Stage 4, or **Background: Striped card**, is for clear liquid. Put a black-and-white vertically striped card behind the beaker.

The overlay shows detected marker IDs, the box, the level line with mL, and tilt. The phone view is uncalibrated. Check the first readings against the printed graduations.

### Lab notebook and graph

Open the [notebook](http://127.0.0.1:8810/#notebook) to create or edit a trial. Record the volume of vinegar actually delivered in mL and the number of visible bubbles counted during the first 10 seconds after contact. Use the same counting method and camera view for each comparison. If foam hides the bubbles, leave the count blank. A measured zero is valid. LabAgent does not turn pixel changes into bubble counts.

With voice connected, you can also dictate a pair of observed measurements, for example “Record 20 mL of vinegar and 15 bubbles in ten seconds.” The scatter plot at the end of the notebook updates as you edit. Each point selects its trial. Only active trials with both measurements appear. You can archive or restore trials and add, edit or delete observations. Original controller events and saved reports stay intact. Each new report includes the comparison table and a snapshot of the graph.

### Household demonstration

Keep free-form viewer tasks dry. For actual vinegar use the separate [taught path](docs/arm.md). Capture poses under **Setup** and validate the whole path with empty labware, then water over a spill tray. Start with empty jaws. Use a tested quantity of vinegar and a premeasured portion of baking soda in an open cup.

Select **New trial** and enter the baking soda mass if known. When the bench is ready, the voice command “Pour the vinegar” requests the taught operation. The **Manual pour** control also uses the taught path. Select **Save observation** to capture the primary view. Record measurements in **Notebook**, then choose **Generate report** to save a report and download its evidence ZIP. Bubbling alone cannot establish final pH.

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

### Optional WSL background service

With systemd running in WSL, use `bash scripts/keep-connected.sh` for the current session in place of the foreground command. To start the bench whenever your WSL user service manager starts, run `bash scripts/keep-connected.sh --install` from the checkout. An existing background run stays uninterrupted. The console restarts on failure and reconnects to read-only feedback. It never enables the arm or replays motion. Windows must still start WSL.

Check with `systemctl --user status labagent-bench`. Run `bash scripts/keep-connected.sh --disable` to turn off future startup. To stop the current service too, wait until the arm is idle and run `systemctl --user stop labagent-bench`.

### Optional phone camera from Windows

Keep both WSL services running. From Windows PowerShell on this workstation, use the same checkout. Install the Python dependencies once and ensure `openssl` is on PATH for the HTTPS certificate.

```powershell
Set-Location '\\wsl.localhost\Ubuntu\home\projects\LabAgent'
py -m pip install -r .\rua_web\requirements.txt
py .\rua_web\server.py --phone
```

On the same trusted Wi-Fi, open the printed private **PHONE CAMERA** link on the phone and press **Start**. The server automatically forwards camera frames to LabAgent on loopback port 8810. Check both views before starting voice control. See the [camera guide](rua_web/README.md).

### Supervised dry trials in WSL

Keep the viewer, console and phone feed running. Use two empty graduated cylinders and an active recorded RUA session. From the repository root, run `.venv314/bin/python -m labagent.trial_cli status`. Replace `status` with one command at a time.

| Command | Effect |
| --- | --- |
| `watch` | Send two full images to Astra after the wrist and phone views settle, then again when the scene changes and settles. Automatic checks are at least 15 seconds apart. |
| `status` | Read the latest observation and separate counts for checks and physical attempts. |
| `check` | Request one fresh two-camera inspection and save it in the notebook. |
| `pause` | Pause automatic visual checks. Use `stop` for motion. |
| `pick` | Explicitly request one physical pickup, a 10 mm test lift and a hold. Keep the terminal connected and supervise the arm. |
| `stop` | Request a software stop from a second terminal. Keep the independent cutoff accessible. |

**Only `pick` requests a pickup in this CLI.** First select **End voice control**, give the trial exclusive wrist control and check that the stationary jaws are empty and fully open. Clear the entire path. The watcher never initiates or replays motion. Inspect the arm after any interruption or uncertain result. The CLI ends the pickup request at the test lift and hold. It does not request a transfer.

While `watch` is active, the trial log also checks for new viewer tasks with recorded motion on the assigned arm. It groups multiple jobs under one attempt. A finished job alone leaves the physical result unverified. The watcher polls the latest run once per second and can miss a task replaced before its final status appears. Check RUA history to reconcile closely spaced runs.

### If feedback drops

- The local service keeps a read-only arm subscription without a browser. It renews the SDK connection on failure with delays of 1, 2, 4, 8 and then 15 seconds. This does not enable motors or take control. A supervisor must address hardware or cloud outages.
- The browser retries a previously active wrist feed with fresh media grants. Voice can reconnect while the microphone is active. Select **End voice control** to release it. A login revocation requires a new `rua auth login`.
- A stale or uncertain result blocks motion. Never assume a missing reply means nothing moved. Review the actual gripper, vessel and position before deciding on any new instruction. Reconnection never replays a job.
- If a job reports a limited pose, check measured coordinates as well as the solver's preview. A completed motor command can still miss its target.

### Camera and measurement limits

The wrist view is the default. A fixed USB camera can be selected instead in **Setup**. Only that stationary view can use the [ArUco reference, cylinder reading and reaction change metrics](docs/vision.md). The optional image analysis needs calibration and repeated physical validation. Pixel change cannot identify a chemical or measure gas production. The vinegar protocol follows a taught path with an operator-prepared quantity. There is no automatic volume top-up.

### Privacy and scope

LabAgent serves loopback only. The optional phone server listens on the LAN. Keep it on a trusted network, use one console tab and keep the bench in direct sight. The local notebook stores transcripts, typed instructions, event details, evidence images and reports under the ignored `.labagent` folder. The browser receives a LiveKit media grant. Viewer tasks use an active [recorded RUA session](https://github.com/Hebbian-Robotics/rua/blob/main/docs/sessions.md#record-the-session), with session recordings separate from the notebook.

Starting voice control shares microphone audio and available camera video with GPT-Live 1.2. The browser combines the wrist and phone views when both are available. Viewer tasks send the instruction and imagery to Astra even when you use the terminal without voice. Visual checks also send images to Astra. Usage charges may apply. See [voice and typed commands](docs/live.md).

### Verification

```bash
export UV_PROJECT_ENVIRONMENT=.venv314
uv run --locked python -m pytest -q
uv run --locked ruff check labagent tests scripts
for file in static/*.js; do node --check "$file"; done
```

Automated checks use isolated fixtures. They do not drive a live robot. Physical operation requires a calibrated arm, supervision and a clear bench. Teach and test the fixed path separately before handling liquids.

[Event checklist, demo shot list and post drafts](docs/submission.md)
