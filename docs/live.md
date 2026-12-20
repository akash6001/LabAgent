# Voice, typed tasks and camera views

[GPT-Live 1.2](https://developers.openai.com/api/docs/models/gpt-live-1.2) receives microphone audio over WebRTC. It handles spoken instructions and notebook requests. [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) handles robot decisions and tool calls. The [Live delegation](https://developers.openai.com/api/docs/guides/live-delegation) configuration requests Fast mode with `service_tier="priority"` and sequences tool calls. Direct Responses vision queries and viewer tasks request `fast`. The service can change the actual processing tier. See [Fast mode](https://developers.openai.com/api/docs/guides/fast-mode) for costs and limits.

GPT-Live 1.2 receives camera video during the two-way voice session. The browser combines the wrist and phone views when both are available. Keep sensitive labels and private conversations outside the capture area. The local notebook can include transcripts and camera evidence.

## Start voice control

1. Set `OPENAI_API_KEY` in the server environment. The project needs Live API access and permission to use the chosen reasoning model. The default is `gpt-6.3-astra`. `LABAGENT_REASONING_MODEL` overrides the managed delegation model only. The viewer and vision helper use Astra.
2. Open [Bench](http://127.0.0.1:8810/?camera=wrist) in a browser with WebRTC support. Allow microphone access. The [phone view](../rua_web/README.md) appears beside the 3D arm when connected. Check **Live feed** for the wrist view. Compare the measured pose and **Arm feedback** with the physical arm.
3. Check the bench, keep people clear of the arm and keep the physical stop accessible. Select **Start voice control**. This one button starts listening and spoken replies together. A spoken request can move the arm directly after automatic checks, without further confirmation. Keep other speakers and recorded audio out of microphone range.
4. Ask “What is the arm status?” Listen for a very short reply from GPT-Live 1.2. Check the on-screen result and notebook for details. Select **End voice control** on the same button before leaving the bench.

## Which images are used

- **Compare views** requests a fresh wrist and phone pair for Astra. It saves the images and observation to the notebook without requesting motion. If either view is stale, wait for both feeds to recover.
- **Save observation** records the primary view on the current trial. Review evidence in **Notebook**.
- For a viewer task, Astra uses current RUA wrist observations. It also receives the latest available phone still and its age since receipt. Network delay may make the image older. On a dropped connection, Bench continues showing the last phone image and labels its age. A delayed image provides orientation only. Live grip, clearance and alignment checks still require current evidence.

## Give a task by voice or text

With a matching active recorded [RUA viewer](http://127.0.0.1:8793/viewer/) session, a live wrist feed and a stationary enabled arm, choose one input.

- **Voice** — Speak one complete request. GPT-Live can answer questions, record notes and request a physical task. For ordinary motion the server passes the current utterance to Astra in the viewer once. A changed, stale or ambiguous transcript may be refused.
- **Command terminal** — Type one task on Bench and press Enter or the send arrow. This uses the viewer directly and works without starting voice control. Treat each submission as a physical instruction. Use **Compare views** or voice for read-only inspection, and **Notebook** for entries and reports.

Describe the desired result in your own words. One request may include several actions. Astra can select unspecified distances, routes and angles using the current evidence. It is instructed to preview moves, inspect feedback and stop when uncertain. Checks can miss obstacles or slip. Supervise the entire path and keep the independent cutoff available.

| Example | What the request means |
| --- | --- |
| “What is the arm status?” | Voice reads readiness and camera status. |
| “Where is the gripper?” | Voice can read measured tool position. |
| “Preview a move 10 millimetres higher.” | Voice requests a reachability check. A pose preview cannot establish clearance along the path. |
| “Lift the empty source cylinder slightly and hold it upright.” | A spoken or typed dry task can involve multiple viewer jobs. Verify the lift and hold yourself. |
| “Move the empty cylinder over the other empty cylinder, tip right, then return upright and hold.” | A supervised dry rehearsal. Use only empty labware and a clearly distinguishable receiver. |
| “Pour the vinegar.” | This spoken protocol requests the separately [taught transfer](arm.md). Keep ordinary viewer tasks dry. |
| “Observe the reaction.” | Voice records an observation on the current trial. |
| “Make a note that foam reached the 40 mL mark.” | Voice records the operator’s observation. |
| “Record 20 mL of vinegar and 15 bubbles in ten seconds.” | Voice logs the stated measurements for the graph. Edit existing values in Notebook. |
| “Generate a report.” | Voice requests a report from the current notebook. |

**Procedure** shows the current or last viewer task, its start time, model and up to six recent tool results. One tool returning or a task ending does not validate a physical result. Check **Arm feedback**, the cameras and the apparatus. The taught pour and notebook actions have their own activity entries, so check **Recent activity** too.

## Interrupt or correct a task

Use **Stop** or Escape. Voice listens for “stop”, “halt”, “abort”, “cancel” and “pause” in transcript fragments, even mid-sentence. Recognition can be late or mistaken. The same words at the beginning of a typed instruction request a software stop. Verify actual motion, grip and liquid flow in person. A tilted vessel may keep pouring. Do not rely on software for emergency protection.

To correct a task, stop it, inspect the bench, then use **Review stop** once it is appropriate to clear the latch. Give a fresh instruction. Clearing a stop does not resume a previous task. A lost response may mean the arm moved. Never retry an uncertain command automatically.

## Local task API

Use the same local Bench service on `http://127.0.0.1:8810` with the wrist feed active. Only the progress endpoint is read-only.

| Endpoint | Contract |
| --- | --- |
| `GET /api/viewer-run` | Returns `state` as `idle`, `offline`, `running`, `stopping` or `ended`. A task summary includes `id`, `started_at_ms`, `model`, `mode`, `tools` with name and status, `outcome` and a sanitized `message`. It omits prompts, arguments and raw output. |
| `POST /api/viewer-task` | Send JSON with only `instruction` (1–1500 characters after trimming) and `request_id` (a fresh UUID), plus the header `X-LabAgent: 1`. This can start motion immediately. The request waits for the task result. Inspect the response for an `error` even on HTTP 200. |

The console reserves each UUID before dispatch. A duplicate returns HTTP 409 while the same app process is running, even after an uncertain result. IDs are held in memory. A process restart clears this protection. Do not resubmit after a timeout. Check the physical arm and the viewer first.

## Connection and troubleshooting

### WSL feedback timestamps

If the Windows clock lags behind network time, first check the host's time sync. On WSL
with Ubuntu chrony running in monitor mode, `chronyc -h ::1 -n -c tracking` can show the
network correction. Set `LABAGENT_WSL_CHRONY=1` in the private local configuration and
restart the idle console to use that reference. LabAgent skips the host-derived PHC0
clock and requires a synchronized network source. It only accepts a positive correction
of up to one second, so a stale arm sample cannot become younger. The system clock
is unchanged. If the reference expires, feedback becomes unavailable.

### RUA wrist camera

The wrist camera subscribes to the named RUA video feed with a watch-only LiveKit grant. The first connection must succeed before automatic recovery starts. If it fails, check the publisher in RUA and connect again.

After a disconnect, mute or interrupted stream, LabAgent requests fresh watch access for the same camera. It retries after 1, 2, 4, 8 and then 16 seconds between attempts. Selecting **Camera off** cancels an active connection or a pending retry. A change of camera name requires a new manual connection.

The microphone stays available while the wrist feed reconnects. A dropped voice connection can reconnect while the same microphone is active. The console never replays an earlier instruction. The wrist camera moves with the gripper. A calibration made with a fixed bench camera does not apply to a moving wrist view.

### GPT-Live

The browser exchanges a [WebRTC offer](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live) with the local server. Only the SDP answer is returned to the browser. The server uses a second [sideband connection](https://developers.openai.com/api/docs/guides/voice-server-controls?api=live) for transcripts, progress and [Responses delegation](https://developers.openai.com/api/docs/guides/live-delegation). It deduplicates repeated tool calls, forwards validated requests to the controller and reports results to the conversation. Use the calibrated fixed camera for quantitative image analysis. Wrist observations are qualitative.

Connection errors before speech may indicate missing Live access or blocked WebRTC or WebSocket traffic. A reasoning validation failure can mean the delegated model is unavailable to this project. End the session, check project settings and reconnect. Never place the project key in client-side JavaScript or paste it into the browser console.
