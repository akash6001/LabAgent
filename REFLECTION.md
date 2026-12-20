# Reflection: how LabAgent got here

LabAgent was built in one day of a physical-AI hackathon, 20 December 2026. The goal: an SO-101 robot arm, run through Hebbian RUA, pours liquid from one measuring cylinder into another. A phone camera watches the bench.

This copy of [Haoming9527/LabAgent](https://github.com/Haoming9527/LabAgent) keeps the full history: 29 commits on 5 branches, and the pull requests #1–#4. Each section below is in plain language first, with technical notes after.

## Who worked on it

The history shows three authors. Git records a name, not a machine, so it can't show which commits came from the machine running Codex.

| Name in git | What that means |
|---|---|
| **Akash** | Commits from Akash's laptop. Most were written by Claude Code sessions working on Akash's instructions. |
| **Shen Haoming** | The repo owner's commits, including the original teammate console. Some of the team's work ran on a separate machine using Codex; these are likely the ones. |
| **Darwin Ho** | The design work (Figma export and design system). |

## The story in six stages

### 1. Getting the camera to mean something (morning)
First, a USB camera was calibrated with a checkerboard, and ArUco tags (printed black-and-white squares) were used to map camera pixels to positions on the table. A simple browser page then showed the arm, the camera with overlays, and a box for typing tasks to RUA's agent.

*Technical:* `camera_calibration/` held the OpenCV checkerboard calibration, an ArUco homography from the table to the arm, and a reusable `vision.py`, with SDK bridge stubs because the SDK wasn't available yet. `rua_web/` added a MuJoCo scene, camera overlays and staged tests.

### 2. The wrist camera was the wrong camera
The camera on the arm moves with the arm, so it's poor at judging where the arm is. The team switched to a phone or laptop camera looking at the bench from the side. That decision stuck for the rest of the day.

*Technical:* commit `510843d`, later written into `HANDOVER.md` (`7896292`).

### 3. A feature-rich console
In parallel, the teammate console (`labagent/`) arrived: voice control, a lab notebook with reaction charts, two cameras, a live arm view, and trial tracking. It then gained Wi-Fi recovery, lower lag and simpler motion handling. A designer contributed a full dark "lab instrument" design system (PR #1).

*Technical:* about 10,000 lines across 45 files in the first commit (`9f51ab8`), then 6 follow-up commits from 12:36 to 13:11. Commands went to the RUA viewer as text. A beaker level and tilt panel was proposed for this console (PR #2) but closed without merging once the direction changed.

### 4. The key insight: the agent couldn't "align"
Simple commands worked ("move left", "turn 30°"). Anything needing judgement, like "align with the cylinder", did not. RUA's agent is a language model with four tools (run a job, preview a pose, stop, observe). It has to guess where things are.

The fix was to stop asking the agent to work it out. The interface measures where things are from the phone and computes each small move itself.

### 5. Rebuild around one job: pour (PR #3)
The console was cut down to what the pour needs:
- calibrate once;
- pick a mode such as "Pour cylinder 1 into cylinder 2";
- set a target volume;
- press Start.

Stop, or the Esc key, halts the arm at any time. Voice, the notebook and trial tracking were removed.

The pour runs in short bursts: tilt, pause, tilt back, wait for the surface to settle, read cylinder 2's level. It repeats until within about 1 mL, then puts the cylinder back down gently. It never just lets go. Every instruction sent to RUA is shown on screen in plain words, such as "Move gripper 12 mm forward".

*Technical:*
- **Calibration:** 8 small arm moves; fitting where the gripper tag appeared in each gives the camera-to-arm rotation and scale.
- **Grasp offset:** taught by holding a cylinder between the open jaws.
- **Alignment loop:** observe, compute the gap in the arm frame, then one move of at most 25 mm, previewed by RUA. It stops on lost tags, jumping readings, stalls or a failed grip.
- **Moves:** sent through RUA's own agent tool (`run_job` via `RobotTools`), inside a recorded RUA agent task.
- **Level reading:** row-contrast step detection in a box tied to the cylinder's tag.
- **Simulator:** renders real tags, so tests run without hardware.

### 6. Measuring the real bench
The code began with guesses that turned out wrong:
- **Tag size:** 30 mm became 20 mm.
- **Tag position:** tags sit near the cylinder tops, not low on the base.
- **Cylinder geometry:** these came from measuring the real cylinders:
  - the 0 mL line is 147 mm below the tag;
  - the 50 mL line is 35 mm below the tag;
  - the foot is 165 mm below the tag;
  - the rim is 15 mm above the tag.

Each change moved the numbers the system relies on: depth, level and pour height.

The last stages added a log file for every run and a small 3D view of the arm (PR #4). The teammate's final commit added unified live controls, better calibration and phone streaming, a saved home position, and a reachability check before moves.

## Timeline (Singapore time)

| Time | Author | Change |
|---|---|---|
| 09:49 | Shen | Empty starting repo |
| 10:21 | Akash | Camera calibration and ArUco mapping |
| 11:20 | Akash | First browser interface (`rua_web`) |
| 11:26–11:47 | Akash | Phone camera instead of the wrist camera; calibration step dropped; Windows steps |
| 11:28 | Shen | Teammate console: voice and lab notebook |
| 11:59 | Shen | Two cameras, live arm view |
| 12:06–12:18 | Darwin | Design system and handover (PR #1, merged) |
| 12:21–12:59 | Akash | HANDOVER corrected: phone camera |
| 12:36–13:11 | Shen | Console: RUA viewer routing, trials, Wi-Fi recovery, latency |
| 12:53–12:58 | Akash | Beaker panels (PR #2, closed, not merged) |
| 14:53 | Akash | Phone-guided pour rebuild (PR #3) |
| 15:13 | Akash | RUA agent tools, target-volume pour, 20 mm tags |
| 15:16 | Akash | Tags near the tops; level box below the tag |
| 15:22 | Akash | PR #3 merged |
| 15:25 | Akash | Rim measurement fix pushed to `main` (missed the merge by a minute) |
| 15:35–15:38 | Akash | Run log and 3D arm view (PR #4, merged) |
| 16:47 | Shen | Unified controls, home position, reachability checks |

## Turning points
1. **Wrist camera → phone camera.** A fixed outside view is what lets you measure the arm.
2. **Many features → one job.** Removing voice, notebook and trials made the pour possible to finish and test.
3. **Asking the agent → telling the agent.** The interface computes each move from the camera. RUA still carries them out and records them.
4. **Timed pour → pour to a target.** Read the level in the cylinder that stays upright, not the one being tilted.
5. **Guesses → measurements.** Tag size and cylinder geometry decide whether any reading is right.

## What was left open
- At the time of these notes, the pour had been tested only in the simulator, not on the real arm with liquid.
- The pour height (195 mm above the target's tag) may be near the limit of the arm's reach. RUA's preview refuses any move it can't make, and the arm then holds.
- With 20 mm tags, depth readings were off by a few millimetres in simulation. Grasp tolerance was loosened from 3 mm to 5 mm to match.
- Some of the teammate's arm tests failed now and then throughout the day.
- Pour settings (tilt angles, burst lengths, side offset) are first guesses to tune with water.

## What I'd do differently
- **Measure the bench first.** Tag size and tag position would have saved two rounds of fixes.
- **Agree on one interface early.** Two consoles were built in parallel before the team settled on one.
- **Use the simulator from the start.** Rendering real tags let the whole pour be tested without hardware.
- **Don't merge while pushing.** The 15:22 merge landed a minute before a fix to the same branch.
