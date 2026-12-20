# Voice and camera

[GPT-Live 1.2](https://developers.openai.com/api/docs/models/gpt-live-1.2) receives microphone audio over WebRTC. It handles spoken instructions and notebook requests. [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) handles robot decisions and tool calls. The [Live delegation](https://developers.openai.com/api/docs/guides/live-delegation) configuration requests Fast mode with `service_tier="priority"` and sequences tool calls. Direct Responses vision queries and viewer pickups use `fast`. The service can change the actual processing tier. See [Fast mode](https://developers.openai.com/api/docs/guides/fast-mode) for costs and limits.

When silent control connects, GPT-Live 1.2 also receives camera video. The browser combines the wrist and phone views when both are available. Keep sensitive labels and private conversations outside the capture area. The local notebook can include transcripts and camera evidence.

## Start silent control

1. Set `OPENAI_API_KEY` in the server environment. The project needs Live API access and permission to use the chosen reasoning model. The default is `gpt-6.3-astra`. `LABAGENT_REASONING_MODEL` overrides the managed delegation model only. The viewer and vision helper use Astra.
2. Open [Bench](http://127.0.0.1:8810/?camera=wrist) in a browser with WebRTC support. Allow microphone access. Check the wrist image and the [optional phone view](../rua_web/README.md). Open **3D arm** to check the measured pose alongside the cameras.
3. Check the bench, keep people clear of the arm and keep the physical stop accessible. Select **Start silent control**. A spoken request can move the arm directly after automatic checks, without further confirmation. Keep other speakers and recorded audio out of microphone range.
4. Ask “What is the arm status?” Read the on-screen result and check the notebook. Spoken replies are disabled. Select **End silent control** before leaving the bench.

## Which images are used

- **Compare views** requests a fresh wrist and phone pair for Astra. It saves the images and observation to the notebook without requesting motion. If either view is stale, wait for both feeds to recover.
- **Save observation** records the primary view on the current trial. Review evidence in **Notebook**.
- For a requested pickup, Astra uses live wrist video from the viewer and a phone still when available at pickup. The phone reference can become outdated as the arm moves. Neither image is calibrated for distance, volume or secure grip. Verify the outcome in person.

## What the operator can request

Ask “Can you control the arm?” to check the available physical actions and readiness. LabAgent uses the installed Hebbian RUA SDK to describe the arm tools to GPT-Live's reasoning model. Status and pose checks are read-only.

| Example | Expected effect |
| --- | --- |
| “What do you see?” | Describe a recent frame, including visible limitations. |
| “Grab the measuring cylinder.” | Request an Astra pickup in the recorded RUA viewer, followed by a 10 mm test lift and a hold. Requires empty, fully open jaws. |
| “What is the arm status?” | Read local status. |
| “What is your arm position?” | Use `observe_robot` to obtain fresh hardware feedback, including the tool position in millimetres. |
| “Check whether this pose is reachable.” | Use `preview_pose` for a specified target. This does not move the arm or check the entire path for obstacles. |
| “Open the gripper by five percent.” | Increase the measured opening by 0.05 if it is within range. |
| “Move forward ten millimetres.” | Translate 10 mm along the robot's positive X axis while preserving orientation. |
| “Rotate joint two by two degrees.” | Increase the second joint angle by 2°. |
| “Rehome, the gripper is empty.” | Return to the saved home pose. Only give this command if the jaws really are empty and the path is clear. |
| “Move up 20 millimeters.” or “Raise the arm two centimetres.” | Raise the unloaded gripper vertically by 20 mm once. |
| “Neutralise the acid.” or “Pour the vinegar.” | Request exactly one taught transfer, subject to local interlocks. The phrase names the task. A pour alone cannot establish final pH. |
| “Stop.” | Request a software stop. Keep the physical stop accessible. |
| “Make a note that the foam reached the 40 mL mark.” | Save the dictated observation on the current trial. |
| “Record 20 mL of vinegar and 15 bubbles in ten seconds.” | Log the spoken measurements on the current trial and update the graph. Edit existing values in the notebook. |
| “Observe the reaction.” | Ask for a local observation. |
| “Generate a report.” | Ask for a report from the notebook. |

## Hands-free motion

Give one explicit instruction at a time. The runtime checks the recent English transcript against the delegated action, verifies the connected bench and checks the physical limits before moving. If a command is unclear, blocked or interrupted, check the bench and give a fresh command when ready. Acknowledging a request does not establish that the movement finished.

For a `run_job` request the server checks the numerical targets against measured arm feedback. Directions use the robot frame. Forward is +X, left is +Y and up is +Z. A translation preserves tool orientation. Joint numbers start at 1. Gripper opening ranges from 0 (closed) to 1 (fully open), with at most 0.10 change in one request. Use “by” for a change or “to” for a target.

Rehoming opens the gripper first and can change its opening again at home. The same instruction must state that the jaws are empty. The controller also checks that they are nearly fully open and the saved home pose is within reach. A `finish` call ends the conversational task while keeping voice connected. It does not stop the robot.

Recognition can be late or mistaken. Voice control does not identify the speaker. “Stop”, “halt”, “abort”, “cancel” and “pause” in input transcript fragments trigger a software stop request without waiting for a reasoning round trip. A tilted vessel can keep pouring after a motion stop. Do not rely on a cloud connection, voice command or spoken acknowledgment for emergency protection.

## Connection and troubleshooting

### RUA wrist camera

The wrist camera subscribes to the named RUA video feed with a watch-only LiveKit grant. The first connection must succeed before automatic recovery starts. If it fails, check the publisher in RUA and connect again.

After a disconnect, mute or interrupted stream, LabAgent requests fresh watch access for the same camera. It retries after 1, 2, 4, 8 and then 16 seconds between attempts. Selecting **Camera off** cancels an active connection or a pending retry. A change of camera name requires a new manual connection.

Reconnection restores only the picture. Inspect the bench and verify the live video before starting a new voice session or requesting a motion. The wrist camera moves with the gripper. A calibration made with a fixed bench camera does not apply to a moving wrist view.

### GPT-Live

The browser exchanges a [WebRTC offer](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live) with the local server. Only the SDP answer is returned to the browser. The server uses a second [sideband connection](https://developers.openai.com/api/docs/guides/voice-server-controls?api=live) for transcripts, progress and [Responses delegation](https://developers.openai.com/api/docs/guides/live-delegation). It deduplicates repeated tool calls, forwards validated requests to the controller and reports results to the conversation. Use the calibrated fixed camera for quantitative image analysis. Wrist observations are qualitative.

Connection errors before speech may indicate missing Live access or blocked WebRTC or WebSocket traffic. A reasoning validation failure can mean the delegated model is unavailable to this project. End the session, check project settings and reconnect. Never place the project key in client-side JavaScript or paste it into the browser console.
