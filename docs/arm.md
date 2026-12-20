# Operate the SO-101 under supervision

This workflow is for an assigned physical arm on RUA Cloud. It uses fixed joint positions, a lightweight open tube, a stable stand and an open receiving cup. The operator sets the amount in the tube. The arm has no liquid shutoff, and a completed motion alone cannot verify a successful pour.

## Before starting

Use the WSL project environment with Python 3.14 and `hebbian-rua==0.3.0`. The 0.3.0 wheel references a native type in a Python annotation during import on Python 3.12. Python 3.14 defers annotation evaluation.

Follow the [RUA Cloud quickstart](https://github.com/Hebbian-Robotics/rua/blob/main/docs/cloud-quickstart.md). On a new machine, use the same WSL account for the CLI and app.

```sh
rua auth login
rua auth status
rua arms robots
rua select ROBOT_ID
rua state
python3 scripts/select_robot.py
```

The selection helper writes only the API origin and assigned robot ID to the ignored `.labagent/robot.env` with owner-only access. With several assignments, use `python3 scripts/select_robot.py --robot ROBOT_ID`. Repeating the command checks the existing selection without overwriting it. For a different assignment, back up the old file and arm profile, then repeat setup and teaching.

A robot with multiple arms also needs `RUA_ARM` set to the role in `rua state`. The hardware name may differ. Shell variables take precedence. LabAgent uses the signed-in CLI to obtain a fresh access token in memory when no `RUA_API_TOKEN` is set. Do not put a token in browser code or in source control.

## Start the official RUA viewer

Use Git, Python 3, the RUA CLI, Node.js 24 and pnpm 12.16.1 in WSL. The helper prefers `.tools/bin` and `.tools/pnpm/bin/pnpm.mjs` over system tools. From the LabAgent checkout, run these commands.

```sh
bash scripts/viewer.sh --check
bash scripts/viewer.sh
```

The first command checks the tools and saved assignment. The second downloads the pinned RUA source into `.tools/rua` if missing, builds the viewer once and starts it in the foreground. Open [the local viewer](http://127.0.0.1:8793/viewer/). Keep this terminal open. After a reboot, repeat the start command. The helper never stops an existing viewer, enables servos or sends a motion job. Use only one operator at a time, since the viewer and LabAgent share a RUA session and jobs reserve the arm one step at a time.

Check the physical arm and the assignment with the on-site supervisor. Confirm the arm is calibrated, its work area is clear and no other operator is controlling it. Test the independent power cutoff and the empty-arm stopping procedure with the supervisor. Keep hands outside the moving envelope and the cutoff accessible. Use a spill tray and keep liquids clear of motors and electronics.

## Try a 20 mm lift before teaching

Clear the area around the entire arm, check that the gripper is empty and have the supervisor enable the stationary arm in RUA. The jaw opening alone cannot confirm an empty gripper. Refresh the arm in LabAgent and review the tool coordinates. With voice connected, say “Move up 20 millimeters.” The command runs directly after its automatic checks.

The action requests a tool position 20 mm higher in world coordinates at the same orientation. RUA previews it before any motion. LabAgent rejects an approximate or unavailable solution, a preview more than 2 mm from target or a change over 0.35 radians in any joint. A valid preview supplies the exact joint targets for one job at a 0.15 rad/s speed cap. The gripper gets no command.

The intermediate path follows joint motion and can curve. Clear the whole sweep. A successful check requires fresh holding feedback within 4 mm of the intended endpoint, with stable jaw opening and orientation. This is a software check on RUA telemetry. Confirm the movement visually. The arm stays raised. No automatic return, repeated lift or downward command follows.

## Capture the pour path

Use an empty tube. Mark the stand and cup locations. Inspect the full route between points, including the wrist sweep and clearance for the tube. Joint-space moves between taught points can follow different arcs from manually guided movement.

The browser teacher and `python -m labagent.teach` only read telemetry. Use [RUA manual controls](https://github.com/Hebbian-Robotics/rua/blob/main/docs/so101-manual-control.md) under direct supervision for the demonstration. Never push powered joints by hand. Pause at each pose and record it while the arm is stationary.

| Capture | Verify at the bench |
| --- | --- |
| Home | The jaws are open at the initial rest position. |
| Approach | The open jaws clear the stand and tube. |
| Grasp | The open jaws surround the supported tube. |
| Lift | Close the jaws using the tested setting. Lift vertically clear of the stand. |
| Above | Hold the tube upright above the receiving cup. |
| Tilt | From Above, roll the wrist clockwise as viewed from the wrist toward the fingertips. The top turns right. Keep the lip over the cup and check clearance. |
| Return | Retrace above, lift and grasp. Open the jaws at the stand. Retrace approach and home. Capture home again. |

The last sample checks the return position. It does not add a new motion. Before saving, use repeated dry trials to determine the tested jaw command and the smallest and largest measured openings consistent with a secure grip. RUA reports jaw opening from 0 (closed) to 1 (open). The empty closing command must be below the held range. The upper end must be more than 0.05 below the open position. A matching jaw reading alone cannot establish a secure grasp.

The saved `.labagent/arm.json` binds to the API origin, robot ID, arm role and physical arm ID. The teacher refuses to overwrite an existing profile. Back up and reteach after hardware, calibration, labware or placement changes.

### Verify the rightward roll

Use the wrist-to-fingertips viewpoint regardless of how the camera is mounted or mirrored. In RUA's [stock SO-101 model](https://github.com/Hebbian-Robotics/rua/blob/main/robots/so101/robot.urdf) and [wrist camera model](https://github.com/Hebbian-Robotics/rua/blob/main/robots/so101/robot-soft-gripper-camera.urdf), the positive `wrist_roll` axis points back toward the wrist. The fixed tool frame turns 180° about Y, placing tool +Z toward the fingertips. A clockwise roll therefore **decreases joint five**.

LabAgent checks the joint name and requires the taught Tilt angle to be below Above by more than twice the existing joint tracking tolerance. This keeps the two accepted wrist ranges separate. The operator chooses and reviews the actual tilt angle using the empty tube. A leftward or ambiguous profile blocks pouring until retaught. LabAgent sends the recorded targets unchanged, monitors for reversal or overshoot, then retraces to Above after a confirmed tilt and dwell. It cannot determine pour direction from the camera image or guarantee the tube clears the cup.

## Supervised verification

1. The operator must enable the arm at home through the RUA viewer or [RUA session controls](https://github.com/Hebbian-Robotics/rua/blob/main/docs/sessions.md). Keep the jaws open at the taught opening. LabAgent never enables or disables the motors on its own.
2. Test the path with empty labware and a clear bench. Check pickup, clearance, tilt, reversal and release. Verify that a displaced tube or blocked camera prevents starting. Observe the return before preparing a new trial.
3. Only after repeated successful dry trials, try a small water load under direct supervision. Verify grip, timing and spill containment. Reassess every change to load, container or bench before using household vinegar and baking soda. Never seal the reaction vessel.

Each move is a separate revision-checked RUA job. The adapter checks the measured pose between jobs, checks the gripper while carrying and rejects stale feedback. The default speed cap is 0.2 rad/s. The tilt dwell is 0.5 seconds plus network and controller latency. These are software settings, not validated precision or safety guarantees.

## Interruptions

A [RUA stop](https://github.com/Hebbian-Robotics/rua/blob/main/docs/control-model.md) brakes and holds the current position. Liquid may still flow from a tilted tube. A disconnected client can leave the last accepted job running. A network stop cannot substitute for an independent physical cutoff. Loss of torque can drop the payload or arm.

If the grasp, motion or stop outcome is uncertain, block further commands, follow the site's physical stop procedure and inspect the arm directly with the supervisor. Use RUA history and live feedback to establish what actually completed. Recover manually before beginning another task. The adapter never retries a failed move or automatically drives home after interruption.
