# LabAgent event submission

**Stop building by 3:30 PM. Submit by 4:45 PM. The deadline is 5:00 PM sharp.** Use the event's local time. These are drafts. Replace every bracketed field with verified details before publishing.

| Time | Deliverable |
| --- | --- |
| 2:00 PM | Pick the most reliable tested demonstration. Start gathering screen captures, a bench shot and a notebook example. |
| 3:30 PM | Freeze changes. Record a continuous take of the supervised demonstration. |
| 4:15 PM | Finish the one-minute edit. Upload to YouTube, check playback and captions, and confirm the link is accessible. |
| 4:30 PM | Check the GitHub link from a signed-out window. Publish LinkedIn and X posts with the working video link. |
| 4:45 PM | Submit all four links through the event form. Save the confirmation. |

## YouTube

**Title** — LabAgent | A voice-controlled SO-101 laboratory assistant

Record the operator’s actual commands and the silent on-screen results. Keep the arm, tube and open cup visible in the same shot. Check the recording for API keys, contact details, phone links and other private information. Label any handoff, replay or time cut. Only demonstrate motions already verified under supervision.

| Time | Shot | Words |
| --- | --- | --- |
| 00–06 | Show the operator standing back from the bench. | “Could a researcher direct a pour without handling the tube?” |
| 06–13 | Show both vessels with their labels and the tray. | “Our test uses vinegar and baking soda as stand-ins for a laboratory procedure.” |
| 13–21 | Show **3D arm**, both cameras and **Compare views**. | “Astra compares two fresh images and saves the observation in our notebook.” |
| 21–43 | Show **Start silent control**, the SO-101 and actual feedback. | Operator says “Pour the vinegar.” Show the outcome, including any refusal or interruption. |
| 43–51 | Show the outcome at the bench. | “[Describe what actually happened.] We didn't measure final pH.” |
| 51–57 | Show a real notebook entry or report. | “Generate a report.” Show the resulting record if available. |
| 57–60 | End card with project name and GitHub link. | “This is LabAgent.” |

If a physical pour hasn't passed supervised testing, use an explicitly labelled empty rehearsal or show the blocked request with the arm stationary. Explain what is still untested. If voice access is unavailable, show the actual manual controls and label the voice integration as pending. Never imply that bubbling proves neutral pH or that this demonstration validates hazardous handling.

**Description draft**

LabAgent explores whether a researcher could direct a physical robot from a distance. GPT-Live 1.2 receives spoken instructions and video from wrist and phone cameras. GPT-6.3 Astra handles robot decisions through Hebbian RUA. The demonstration uses household materials. [State the demonstrated result and one limitation.]

Code and setup guide at https://github.com/Haoming9527/LabAgent

## LinkedIn draft

How much of a lab procedure could you direct without touching the equipment?

At [event], we built LabAgent around a single supervised task. A researcher asks an SO-101 arm to pour vinegar into an open cup of baking soda. The software pairs GPT-Live 1.2 for voice and video with GPT-6.3 Astra for robot decisions and Hebbian RUA for control. Each report charts recorded vinegar volume against the first ten seconds of bubble counts.

[Describe one verified result from the video and one thing you learned.]

We chose household materials so we could explore remote handling without testing on hazardous substances. Establishing safe use in a real laboratory would require separate validation.

Watch the one-minute demo [YouTube URL]

Explore the code https://github.com/Haoming9527/LabAgent

## X draft

Can a researcher direct a pour from a distance? LabAgent explores that question with GPT-Live 1.2, GPT-6.3 Astra, Hebbian RUA and an SO-101 wrist camera. [Short verified result.]

[YouTube URL] https://github.com/Haoming9527/LabAgent
