# RUA tools and motion paths

Follow [the arm guide](arm.md) to select the assignment and [the voice guide](live.md) for voice and terminal commands. Supervise the arm with the independent cutoff accessible. Use one controller at a time.

## Voice and terminal

GPT-Live exposes two read-only RUA tools directly, `observe_robot` and `preview_pose`. LabAgent handles stop requests locally. A preview checks reachability, leaving path clearance to be verified separately.

Ordinary spoken and typed motion requests go through `viewer_task` to the recorded RUA viewer session. The viewer agent owns execution. Direct native jobs, relative translations and rehoming are absent from the voice tool catalog. The taught vinegar pour has its own execution path.

## Native controller internals

The following limits describe the separate Python implementation in `labagent/native.py`. They do not describe the viewer agent's motion limits.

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
