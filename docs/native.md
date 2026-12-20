# Using RUA tools from GPT-Live

Follow [the arm guide](arm.md) to select the assignment. Keep the operator at the bench with the independent cutoff accessible. Use one controller at a time. Do not run the viewer's agent alongside LabAgent.

LabAgent requests session recording for all motion, as required by the event server. Read-only feedback monitoring does not start a control session. A live connection can report disabled motors.

LabAgent exposes all five RUA robot tools for the selected arm to GPT-6.3 Astra Fast. **An explicit spoken motion command can move the robot immediately**, without a per-job approval screen. The model cannot enable motors, dismiss faults or choose another robot. Clear the workspace before speaking and keep other conversations away from the microphone.

| Tool | What happens |
| --- | --- |
| `observe_robot` | Reads tool coordinates, orientation, joints, jaw opening and controller state. The live camera supplies video separately. The history option returns the last confirmed native result in this process. |
| `preview_pose` | Checks up to eight poses without moving. A reachable endpoint does not guarantee obstacle clearance along the path. |
| `run_job` | Checks the requested steps against current feedback and executes the resulting plan once. |
| `rehome` | Opens the gripper first, returns to the saved joint position and restores the saved jaw opening. Only request this with an empty, fully open gripper and a clear path. |
| `stop` | Invalidates any pending plan. During a native action LabAgent requests job cancellation and a powered hold. No automatic return follows. |

Try asking “Where is the gripper?” and then “Preview a move 10 mm higher with the same orientation.” Neither request should move the arm. For a small jaw movement with empty jaws and clear surroundings, say “Open the gripper by five percent.” Say “Stop” to interrupt. If the robot responds unexpectedly, use the independent cutoff.

## Motion limits

Coordinates are in millimetres in RUA's world frame. Joint values use degrees. Jaw opening runs from 0 closed to 1 open. A single-use internal plan expires if submission has not started within 10 seconds. A change in the device, revision, starting pose, gripper or request can invalidate the action.

- A job supports up to three settled pose targets, at most 35 mm per step and 75 mm total. The RUA preview must meet its own tolerance, with position error at most 2 mm and no joint change over 15° per step. LabAgent sends the resulting joint targets separately and verifies each endpoint before continuing.
- A direct joint request is one step with at most 5° total absolute joint travel.
- A jaw request is a separate step of at most 0.10 of calibrated travel from the measured opening. Even a small change could release an object. Only use direct jaw commands when empty. If RUA reports contact or an uncertain jaw result, secure any load and verify full opening manually in RUA. The controller's opening measurement cannot prove the jaws are empty.
- Job speed is capped at 10°/s. Continuous waypoints, simultaneous arm and jaw motions, and custom timing or acceleration are outside this interface.
- Native rehome uses the RUA controller speed setting, which can be **much faster** than a job. LabAgent requires an opening within 0.02 of fully open, a controller maximum of at most 2.5 rad/s, at most 15° per joint and at most 20° in total absolute joint travel. Check the full path and ensure nothing can be pinched when RUA restores the saved jaw opening. The arm state exposes the saved joints but omits the saved opening.

Software checks cannot guarantee collision avoidance, secure grasp or liquid containment. If feedback becomes uncertain, inspect the physical arm and RUA history. A command may already have taken effect even when its result is unavailable. LabAgent never automatically retries a motion.

## Pickup in the viewer

The dedicated `pick_cylinder` request uses the pinned RUA example viewer on loopback port 8793. It checks that the viewer and SDK share the same recorded session, robot, arm and active wrist camera. The jaws must be fully open and empty. The request asks the viewer's Astra agent to grasp one upright cylinder, lift 10 mm to check it, then hold. Use it with empty labware and a clear workspace. The viewer owns that motion sequence. The local monitor checks feedback and can request a stop, but cannot guarantee the exact path or travel. No follow-up action is issued automatically. The notebook labels this result unverified.

The taught pour starts at the recorded home pose with an empty open gripper. It requires a rightward wrist roll at the tilt pose. It does not resume from a viewer pickup.
