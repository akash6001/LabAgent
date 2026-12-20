# Handover: integrating the Figma design into LabAgent

**Audience:** the next engineer or AI agent working on the LabAgent console UI.
**Branch:** `figma-design`. Nothing in `static/` or `labagent/` has been changed yet. This branch only adds the design source and these docs.
**Read with:** [`DESIGN.md`](DESIGN.md), which holds the tokens, type, components and rules. This file covers how to apply them.

---

## 0. TL;DR for an agent

1. The new look is a **dark, instrument-style UI**: black, hairlines, lime accent, Inter Tight and Geist Mono. It lives in `design/figma-make/` as a React + Vite + Tailwind v4 + three.js app made in **Figma Make**. **That app is simulation only** and talks to no backend.
2. The real console is **vanilla HTML/CSS/JS** in `static/` (`index.html`, `bench.css`, `bench.js`), served by FastAPI (`labagent/app.py`) on `127.0.0.1:8810`. It drives a **real SO-101 arm**.
3. **Recommended path (Option A):** restyle `static/` using `DESIGN.md`, and keep every element ID and safety behaviour. Don't swap in the React app.
4. **Never break:** the Stop button, the **Escape = Stop** shortcut, the `#alarm` latch, the `X-LabAgent: 1` API header, and the ID contract in §3.2.
5. Work in small commits. After each one, run the console and do the manual check in §7.

---

## 1. What's on this branch

```
DESIGN.md                    ← design system (tokens, type, components, contrast)
HANDOVER.md                  ← this file
design/
  figma-make/                ← exported Figma Make project (source of truth for visuals)
    .figma/                  ← Figma Make metadata, keep it so the project can be re-imported
    index.html               ← loads src/main.tsx; title "Hebbian® — Robotic Liquid Handling"
    package.json, pnpm-lock.yaml, .mise.toml (Node 22, pnpm 10.34.3)
    vite.config.ts           ← React + Tailwind plugins, `@` → src, dev port 8443
    public/
      favicon.png            ← 96×96
      hebbian-camera.webp    ← 960×540 demo still (arm pipetting into two beakers)
    src/
      main.tsx               ← mounts <App/>
      App.tsx                ← ~740 lines: all UI, state machine, dialogs
      RobotScene.tsx         ← ~480 lines: three.js digital twin of a generic arm
      index.css              ← ALL styling (plain CSS, Tailwind only imported)
  reference/
    desktop-1600.png         ← render at 1600×900
    mobile-420.png           ← render at 420 wide (full page)
```

Not included, on purpose: `node_modules/`, `dist/`, and Figma Make's own `AGENTS.md`/`CLAUDE.md`. Those two files are instructions for Figma's in-browser agent. They say a dev server is already running on `$PORT`, which isn't true here, so they would mislead a coding agent.

### Run the design locally

```bash
cd design/figma-make
pnpm install            # or: npm install
pnpm dev                # Vite on http://localhost:8443  (or: npx vite --port 8443)
```

Verified on this branch: `tsc --noEmit` passes, and `vite build` passes (JS 838 KB, 225 KB gzip, mostly three.js; CSS 21 KB). If the `@figma/*` Vite plugins fail outside Figma Make, delete them from `vite.config.ts`. Only `react()` and `tailwindcss()` matter.

### Try the design's interactions

- Type `Transfer 20 mL` or `status` into the command bar and press Enter.
- Use **Prepare transfer** to open the review dialog, then **Confirm** to run the 6 simulated steps (≈15 s).
- Pause, Resume and Stop are in the procedure panel. The ⌄ toggle shows the step list.
- Settings (top right) holds the feed source (demo, connecting, disconnected) and *Simulate fault*.
- Drag the 3D arm to orbit it, and scroll to zoom. ⤢ makes it fullscreen and Esc exits.

---

## 2. Component breakdown (design side)

All in `design/figma-make/src/App.tsx` unless noted. Class names are in `index.css`.

| # | Component | Element / class | Holds | State it reads |
|---|---|---|---|---|
| A | **Topbar** | `header.topbar` | `HEBBIAN®` wordmark, `[ ROBOTIC LIQUID HANDLING ]`, system status dot, settings button | `systemFault` |
| B | **Stage / digital twin** | `section.simulation` + `<RobotScene>` | Hero type `LIQUID / TRANSFER.`, overlays (id, mode chip, caption, XYZ, orbit hint), reset/expand | `status`, `activeStep`, `elapsed`, `measured`, `collected`, `expanded` |
| C | **Command terminal** | `form.command` + `.popover.history` | History toggle, text input, send; regex parses `Transfer N mL` / `status` | `command`, `history` |
| D | **[01] Live feed** | `article.instrument.feed` | Camera still with `CAM 01` + clock, expand, caption | `feedState` (`demo`/`connecting`/`disconnected`) |
| E | **[02] Procedure** | `article.instrument.procedure` | `01 / 06`, 6 segments, step caption, Pause/Resume/Stop, step-list popover | `status`, `activeStep` |
| F | **[03] Target volume** | `article.instrument.volume` | −/+ stepper, big number input, range slider, dispensed, `PREPARE TRANSFER` | `volume`, `dispensed` |
| G | **Dialogs** | `.overlay > .dialog` | `confirm` (transfer review), `camera` (big feed), `settings`, `help` | `dialog` |
| H | **Footer** | `footer.footer` | Version, `NO HARDWARE CONNECTED`, Controls help | — |
| I | **3D scene** | `RobotScene.tsx` | Arm, vessels, fluid, orbit controls, WebGL fallback | props from B |

The state machine is `Status = "ready" | "running" | "paused" | "complete" | "stopped" | "fault"`. The six `STEPS` are: Positioning arm, Aligning instrument, Collecting liquid, Moving to target vessel, Dispensing liquid, Returning to home position. Their timings are fake (`DURATIONS`).

---

## 3. The real console (what you are restyling)

### 3.1 Architecture

- `labagent/app.py` mounts `static/` at `/` (`StaticFiles(html=True)`). **No build step.** Edit a file, reload the browser, done.
- `static/index.html` has three "pages" toggled by hash: `#bench`, `#notebook` and `#setup`. `navigate()` in `bench.js` hides the `<section>` whose id doesn't match the hash, so **the section ids must stay `bench`, `notebook` and `setup`**, and each `nav a` must keep its `href="#…"`.
- `static/bench.js` (ES module, ~600 lines) polls `GET /api/state` every **800 ms** and repaints. Actions go to `POST /api/command` as `{action, …}`. Other endpoints: `/api/frame`, `/api/live` (voice SDP via `live.js`), `/api/notebook`, `/api/reports/*`, `/api/snapshot`, `/api/rua-camera`.
- Every request sends `X-LabAgent: 1` and `X-Camera-Source`. The server rejects non-GET requests without `X-LabAgent: 1` (`app.py:119`), and voice also needs `X-LabAgent-Voice` (`live.js`). Don't touch `api()` or `live.js` headers.
- Icons: any element with `data-icon="name"` gets an SVG prepended from the `glyphs` map at the top of `bench.js`. `icon(el, label)` is also used to swap text and icon on `#lock`.
- Run it with `bash scripts/console.sh`, then open http://127.0.0.1:8810. It works without the arm connected: the robot shows as offline and motion buttons stay disabled. That's fine for visual work.

### 3.2 The ID contract: do not rename or remove

`bench.js` calls `document.getElementById` on every one of these. Rename or remove one and the console throws on load or silently stops updating.

```
addNote alarm analysis archived archiveList archiveTitle archiveTrial armName
authorize bubbleCount bubblePlot calibrate cameras camhint camrow camstate cancel
confirm contents dialogForm dialogTitle discard editTrial emptyGraph entries events
graphCount graphData graphReadout guide lock markers modal noPreview observe openCam
overlay phase pointTable poses preview record reference report reset resolution robot
route savePath setupCam sodaMass standby stop tagList taught toast trialnum trials
video vinegarVolume voice voiceStatus wave
```

Also kept by behaviour: `nav a[href^="#"]`, `[data-icon]`, `section#bench/#notebook/#setup`, `dialog#modal` (a real `<dialog>`), and `#contents` containing a `<pre>` and an `<a>` for reports.

You **may** freely: wrap elements in new containers, reorder them in the DOM, add classes, add purely visual elements, and change all of `bench.css`.

To check you didn't break the contract, run this from the repo root after editing `index.html`:

```bash
for id in $(grep -oE '\$\("[A-Za-z]+"\)' static/bench.js | sort -u | sed -E 's/\$\("(.*)"\)/\1/'); do
  grep -q "id=\"$id\"" static/index.html || echo "MISSING #$id"
done
```

### 3.3 Safety behaviour that must survive the restyle

| Behaviour | Where | Rule |
|---|---|---|
| **Stop button** | `button#stop` in header, `bench.js:340` | Always visible, at every breakpoint, never covered by a dialog or popover. Style it as the "Proposed global Stop" in DESIGN §2.2. |
| **Escape = Stop** | `bench.js:341`, a global `keydown` listener | **Conflicts with the design**, which uses Esc to close dialogs and exit fullscreen. In LabAgent, **Esc must keep triggering Stop.** If you add any Esc-to-close, it must *also* stop, or use a different key. Don't `stopPropagation()` Escape anywhere. |
| **Latched stop alert** | `#alarm` + `#reset` | Shown when `state.latched`. Make it impossible to miss: full-width `--danger` bar under the topbar. |
| **Disabled motion buttons** | `#authorize`, `#observe`, `#calibrate` | `bench.js` sets `.disabled` from live state. Style `:disabled` clearly (DESIGN §2.2) and never override it with CSS `pointer-events`. |
| **Lost-contact toast** | `toast()` | "Lost controller contact. Check the physical cutoff." The toast must sit above everything and be readable. |
| **Footer safety line** | `index.html` footer | Keep the text: Stop applies to LabAgent motion, and the physical cutoff is for emergencies. |

---

## 4. Design → LabAgent mapping

| Design component | LabAgent element(s) | What to do |
|---|---|---|
| **A. Topbar** wordmark | `.brand` (`mark.svg` + "LabAgent") | Apply wordmark type (sans 800, −0.072em). **Keep the text "LabAgent"** until the team decides on branding (§6). |
| A. Centre label | — (new) | Optional `[ LAB ASSISTANT ]`-style mono label. Hide below 760px. |
| A. System status | `#phase` pill + `#lock` | Restyle `#phase` as the status dot and mono label. Its `.on` class means active, so use `--accent`. When latched (`textContent === "Stopped"`) use `--danger`. |
| A. Settings button | `nav a[href="#setup"]` | Keep the nav links (Bench / Notebook / Setup) as mono uppercase tabs. `.active` gets `--fg` plus an underline, and inactive tabs use `--subtle`. |
| — | `button#stop` | **No design equivalent.** Add it per DESIGN §2.2 "Proposed global Stop". |
| **B. Stage** | `.feed` with `video#video`, `canvas#overlay`, `#standby`, `#camrow` | The **phone camera becomes the stage**: a phone on a stand beside the bench, at about beaker height, looking at the arm and the beaker from the side. **Not the wrist camera.** It moves with the arm and can't see the beaker once it's grabbed, and the level and tilt readings need a side view. Choose the phone in `#cameras` as a browser camera: iPhone Continuity Camera on a Mac, or a phone-webcam app on Windows. `rua_web/` also takes a phone feed (`--phone`, or an IP-camera URL). The wrist camera stays in `#cameras` as a secondary view. Apply the `--stage` background, the overlay chrome (top-left id `PHONE CAM / BENCH`, top-right mode chip that reads `LIVE` / `STANDBY` from `#camstate`), and `#resolution` as the bottom-left readout. `canvas#overlay` must stay absolutely stacked over the video. Hero type: optional, behind `#standby` only (when no video). |
| B. 3D digital twin | — | **Leave it out for now** (see §5). |
| **C. Command terminal** | Voice block: `#wave`, `#route`, `#voiceStatus`, `button#voice` | LabAgent is **voice-first**, so the "terminal" becomes the voice bar. Use `#wave` where the input is, `#voiceStatus` as the 9px mono label above it, `#route` as a mono caption, and `#voice` as the bone send button (mic icon instead of ↗). The history popover becomes `#events` (recent activity). |
| **D. [01] Live feed** | In Setup: `#preview`, `#reference`, `#noPreview`, `#cameras` | The fixed phone/USB-camera preview on the Setup page uses the feed panel style. The chip reads from camera state, and `#cameras` uses the select style. |
| **E. [02] Procedure** | `#phase`, `#taught`, `#markers`, `#guide`, `#events` | The big numeral shows taught-path progress. The **real pour** (`labagent/arm.py`, the loop near line 688) reports **12 targets in order**: `approach, grasp, close, lift, above, tilt, above, lift, grasp, release, approach, home`. After each one, `bench.py _progress()` sets `state.phase` to that name. **The names repeat, so the phase name alone can't give the step number.** Either show 12 segments, or group them into 6 (`Approach` · `Grasp` · `Lift & carry` · `Pour (tilt)` · `Return tube` · `Home`). In both cases the step number has to come from the backend (see §7 step 6). `#guide` is the caption. **Don't add the design's Pause/Resume.** The backend has no pause; only Stop exists. |
| **F. [03] Target volume** | Notebook `#vinegarVolume`, `#sodaMass`, `#bubbleCount`; bench `#authorize` ("Manual pour") | Use the big-number-and-mono-label pattern for the trial measurements. Restyle `#authorize` as the full-width primary button. **Don't add a volume slider that implies the arm dispenses a chosen mL.** The README says the arm doesn't know the amount in the tube. |
| **G. Dialogs** | `dialog#modal` (`#dialogTitle`, `#contents`, `#cancel`, `#confirm`) | Apply the dialog style: `--surface-1`, square, mono bracket head, 39px title, secondary then primary actions. Native `<dialog>` already traps focus. |
| G. Transfer review route | Inside `#contents` when confirming a pour or path save | Good pattern for "what will physically happen". Use it in `#savePath` review and report previews. |
| **H. Footer** | `<footer>` | 3-column mono row: `LABAGENT CONSOLE / V.xx` · real hardware state (`ARM ONLINE` / `NO HARDWARE CONNECTED`, from `#robot`) · safety line. |
| Toast | `#toast` | `--surface-1`, 1px `--line-control`, mono 11px, bottom-centre, above `#stop` in stacking order but never covering it. |
| Notebook graph | `svg#bubblePlot` | Axes and grid `--line`, series `--accent`, labels mono `--subtle`. |
| Notebook entries | `#entries`, `#archived` | Hairline-separated rows, like the design's history `.entry` (mono role label above text). `.warn` rows: `--danger-text`. |

---

## 5. Design parts that are simulation only

| Design piece | Problem | Recommendation |
|---|---|---|
| `RobotScene.tsx` 3D arm | A generic 6-axis arm with fake IK, **not the SO-101**, and not driven by real joints. Adds about 600 KB of three.js. | Leave it out of the console for now. **Later**, if `/api/state` exposes measured joint angles, a SO-101 model driven by those could replace `rua_web/`'s viewer. Label it `DIGITAL TWIN` and only show it when it gets real data. |
| `hebbian-camera.webp` | A stock still presented as a live camera | Never show it as a feed. Use it, if at all, as the `#standby` illustration (replacing `bench.svg`) **with a "Camera off" label**. |
| `Transfer N mL` command + confirm dialog | README: spoken motion requests take effect **directly** without a second confirmation, and the arm doesn't meter volume | Don't add a typed transfer command or mL confirm. Keep the voice flow. |
| Pause / Resume | No backend support | Leave them out. |
| Simulate fault / feed select in Settings | Demo controls | Leave them out. The real camera select is `#cameras` in Setup. |
| `SYSTEM ONLINE` (always) | Hard-coded | Drive it from `/api/state` (robot online, voice connected, latched). |

---

## 6. Open decisions for the team (ask, don't guess)

1. **Wordmark:** the design says **HEBBIAN®**, but the product is **LabAgent**. Hebbian is the robotics platform (RUA Cloud). Using its name or ® on this console may need their OK. Default: keep "LabAgent".
2. **Theme:** dark only (design), or keep a light theme too? Default: dark only, since the camera feed reads better on black.
3. **Fonts:** self-host Inter Tight and Geist Mono in `static/fonts/` (works offline at the bench), or use the Google Fonts CDN. Default: self-host.
4. **Escape key:** confirm the team wants Esc to stay "Stop" (current behaviour, and the safe default).
5. **3D twin:** worth building against real SO-101 joint feedback later?

---

## 7. Step-by-step plan (Option A, restyle in place)

Do one commit per step and check after each one.

1. **Tokens and fonts.** Replace `:root` in `static/bench.css` with the block in DESIGN §10. Add `@font-face` for Inter Tight (400–800) and Geist Mono (400–600) from `static/fonts/*.woff2`. Set `body { background: var(--bg); color: var(--fg); font: 15px/1.4 var(--sans); }`. Everything will look odd until step 3, which is expected.
2. **Buttons.** Map the existing classes to the design's button levels:
   - `.blue` (primary action) → primary (bone, black text, lime on hover).
   - `.dark` → secondary.
   - Plain `button` → ghost.
   - `.stop` → the global Stop spec.
   - Remove all `border-radius`. Add `:disabled` and `:focus-visible` styles.
3. **Shell layout.** Restyle `header`, `.wrap`, `.layout` (currently `1.92fr 1fr` grid) and `.panel`:
   - Topbar: 68px with a hairline under it.
   - Workspace: `minmax(0,2.55fr) minmax(294px,1fr)`.
   - Side panels: separate them with hairlines, not cards.
   - Add `[01]`-style mono indices to the panel headings (markup change only, keep the IDs).
4. **Stage (camera).** Restyle `.feed`, `#standby`, `#camrow`, `#camstate` and `#resolution` as in §4 B. The stage shows the **phone camera on a stand, not the wrist camera** (§4 B). Keep `canvas#overlay` aligned with the video.
5. **Voice bar.** Restyle the voice block as the command terminal (§4 C).
6. **Procedure.** This needs a step number, which `/api/state` doesn't send yet.
   - **Backend:** count completed targets in `Bench._progress()` (`labagent/bench.py`) and expose `step` and `steps` (12) in `status()`. Reset `step` in `start()`. Add a test in `tests/test_bench.py`.
   - **Frontend:** in `bench.js` `refresh()`, render the big `NN / 12` numeral (or `/ 06` if you group the targets) and the segments from `state.step`. Pick the done, current and failed states from `running`, `latched` and `step`.
   - Don't infer the step from `state.phase`, because the target names repeat.
   - This is the only logic change in Option A. Keep it small and in its own commit.
7. **Notebook and Setup pages.** Apply panel, row, form-field (square, 1px `--line-control`, `--surface-1`), select and graph styles.
8. **Dialog, toast and alert.** As in §4.
9. **Icons.** Swap the `glyphs` paths for lucide paths (DESIGN §5).
10. **Responsive.** Match the 1080px and 760px breakpoints. Check that `#stop` stays visible and no row overflows sideways at 390px.

**Option B (not recommended now):** port the React app and wire it to `/api/*`. This means a Node build step in a Python repo, re-implementing about 600 lines of `bench.js` behaviour (voice, LiveKit camera, notebook, setup, safety) in React, and new tests. Consider it only after Option A ships and the team wants React for other reasons.

---

## 8. Verification checklist (do this before each PR)

No automated tests cover the UI (`tests/` covers the Python backend), so check by hand:

- [ ] `uv run --locked python -m pytest -q` still passes (the README's command).
- [ ] The ID-contract script in §3.2 prints nothing.
- [ ] `bash scripts/console.sh`, then http://127.0.0.1:8810 loads with **no console errors** (DevTools).
- [ ] Bench, Notebook and Setup tabs switch, and the URL hash updates.
- [ ] **Stop** is visible on all three pages at 1600, 1280×720, 1000, 760 and 390px wide.
- [ ] Pressing **Esc** shows the stop toast or alert (with no arm you'll see "Stop unconfirmed…", which is fine).
- [ ] Open camera: the video fills the stage and the overlay canvas lines up. Close camera: `#standby` shows.
- [ ] Disabled `#authorize` looks disabled. The latched alert (`#alarm`) is red and unmissable.
- [ ] Open the modal (e.g. Report): focus is inside and Cancel works.
- [ ] Contrast: any new colour pair is ≥ 4.5:1 for text (DESIGN §11 script).
- [ ] Reduced motion: no transitions with *Emulate prefers-reduced-motion* on.
- [ ] Screenshot the result next to `design/reference/desktop-1600.png` and attach both to the PR.

---

## 9. Using DESIGN.md to improve the design later

- **Changing a value** (a colour, size or spacing): change it in DESIGN.md first, so the table stays the source of truth, then in `static/bench.css` `:root`. Never hard-code a hex in a rule. Add a token.
- **Adding a component:** compose it from the existing patterns (DESIGN §6). Add a short spec to DESIGN §6 with anatomy and states.
- **Updating from Figma:** re-export from Figma Make, replace `design/figma-make/` (keep `.figma/`, drop `node_modules`, `dist`, `AGENTS.md` and `CLAUDE.md`), diff `src/index.css`, and update DESIGN.md before touching `static/`.
- **Known improvements** (DESIGN §11): larger minimum text for status, retire the failing greys, self-host fonts, fix overflow at 420px, and lazy-load three.js if the twin comes back.
