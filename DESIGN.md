# LabAgent design system

This document describes the visual language of the **Robotic Liquid Interface** design, made in Figma Make. Use it whenever you build or restyle LabAgent UI.

- **Source of truth:** [`design/figma-make/src/index.css`](design/figma-make/src/index.css) for styles, and [`design/figma-make/src/App.tsx`](design/figma-make/src/App.tsx) for structure and behaviour.
- **Reference renders:** [`design/reference/desktop-1600.png`](design/reference/desktop-1600.png) and [`design/reference/mobile-420.png`](design/reference/mobile-420.png).
- **Integration plan:** [`HANDOVER.md`](HANDOVER.md).

Values below are copied from the export. Where the export uses many near-identical greys, this document groups them into one token and lists the originals, so new code has fewer values to choose from. Items marked **Proposed** are not in the Figma design. They fill gaps LabAgent needs, such as a global Stop button.

---

## 1. Design principles

1. **Instrument, not app.** The design looks like lab equipment: a black chassis, hairline rules, and monospaced readouts. It uses no cards, shadows or rounded corners.
2. **One accent colour, used for state.** Lime `#d2f8a5` means "live, OK, active, focused". It is never decoration or a large fill.
3. **Big numbers, small labels.** The current value is shown huge, in tight sans type (`01 / 06`, `20 mL`). Its label is tiny mono uppercase text.
4. **Technical editorial tone.** Labels use brackets and indices (`[01] LIVE FEED`, `[ SIMULATION ]`, `FIG. 01 — HB–01`), like a technical drawing.
5. **Honest status.** Every panel says what it is showing: `DEMO`, `SIMULATION MODE`, `NO HARDWARE CONNECTED`. LabAgent must keep this honesty and show real state.

---

## 2. Colour

### 2.1 Core tokens

| Token (proposed name) | Value | Role | Original variable / literals |
|---|---|---|---|
| `--bg` | `#0a0a0a` | Page and chassis background | `--bg` |
| `--surface-1` | `#101010` | Chips, popovers, dialogs, overlay buttons | `#101010`, `#111` |
| `--surface-2` | `#141414` | Secondary button fill | `#141414`, `#181818` (select) |
| `--surface-hover` | `#202020` | Ghost/icon button hover | `#202020` |
| `--surface-hover-2` | `#292929` | Secondary button hover | `#292929` |
| `--line` | `#2c2c2c` | Structural dividers (panel edges, header rule) | `--line`, `#252525` (list rows) |
| `--line-control` | `#383838` | Borders on controls, camera frame and popovers | `#303030` `#343434` `#383838` `#3a3a3a` `#3c3c3c` |
| `--line-hover` | `#414141` | Control border on hover | `#414141` |
| `--fg` | `#eaeae7` | Primary text and big numerals | `--fg`, `#e9e9e6` (hero), `#ededeb` |
| `--muted` | `#a2a2a0` | Secondary text and body copy in dialogs | `--muted`, `#a4a4a0`, `#aeaeaa`, `#acacaa` |
| `--subtle` | `#929290` | Mono captions and meta rows | `#929290` `#939391` `#969694` `#949490` `#91918f` |
| `--dim` | `#777775` | Decorative marks only (see contrast) | `--dim`, `#777` |
| `--primary` | `#e8e8e4` | **Primary** button fill ("bone") | `#e8e8e4`, `#e7e7e3` (send) |
| `--on-primary` | `#111111` | Text and icons on primary and accent fills | `#111` |
| `--accent` | `#d2f8a5` | Live/OK/active state, focus ring, primary hover | `--accent` |
| `--accent-glow` | `#c8f69555` | Glow around the live dot | `box-shadow` on `.system i` |
| `--danger` | `#ff826e` | Fault marks: dots, failed segments | `#ff826e` |
| `--danger-text` | `#ff9c8d` | Fault/stop text, error messages | `#ff9c8d` |
| `--warning` | `#f4ce80` | Paused, connecting | `#f4ce80` |
| `--neutral-status` | `#92928e` | Idle/ready/offline dots | `#92928d`, `#92928e` |

**Stage background:** `radial-gradient(ellipse at 64% 64%, #1b1c1e 0%, #101011 40%, #0a0a0a 70%)`. This is the only gradient. Use it only on the main stage (simulation or camera area).

### 2.2 Primary, secondary and accent

| Level | Looks like | Use for | CSS class in export |
|---|---|---|---|
| **Primary** | Bone fill `--primary`, black text, mono uppercase, arrow icon at right. Hover turns it lime `--accent`. | The one main action in a panel or dialog (`PREPARE TRANSFER`, `CONFIRM TRANSFER`, send) | `.prepare-btn`, `.send-btn` |
| **Secondary** | Dark `--surface-2` fill, 1px `--line-control` border, light text. Hover `--surface-hover-2`. | Cancel, Pause/Resume, settings actions | `.secondary-btn`, `.operating button` |
| **Ghost / icon** | Transparent, `#bbb` icon. Hover gets `--surface-hover` and a `--line-hover` border. | Toolbar icons, close, steppers, expand | `.icon-btn` (+ `.adjust`, `.section-toggle`) |
| **Destructive** | Secondary button with `--danger-text` text | Stop inside the procedure panel | `.operating .stop` |
| **Accent** | Lime. Not a button colour by itself. | Status dots, focus outline, active steps, primary hover, focused field label | `--accent` |

Rules:
- Use **at most one primary button per panel or dialog.**
- Disabled primary: `#222` fill, `#333` border, `#939390` text. Disabled ghost: `opacity: .35`.
- **Proposed: global Stop (LabAgent needs this).** The design has no always-visible Stop. LabAgent must keep `#stop` in the header. Style: `--surface-1` fill, 1px `--danger` border, `--danger-text` text, mono uppercase `STOP`, at least 40px tall. On hover, fill it `--danger` with `--on-primary` text. When the stop is latched, keep it solid red. It must be visible on every screen and at every breakpoint.

### 2.3 Status colours

| State | Dot / mark | Label text |
|---|---|---|
| Online / running / complete / done | `--accent` | `--fg` or `--accent` |
| Paused / connecting | `--warning` | `--fg` |
| Ready / idle / offline | `--neutral-status` | `--subtle` |
| Fault / failed / stopped by fault | `--danger` | `--danger-text` |

Status dots are 5–6px circles. They are the only round shapes in the UI.

### 2.4 Contrast against `--bg` (WCAG 2.x)

| Colour | Ratio | Verdict |
|---|---|---|
| `--fg` `#eaeae7` | 16.4 | ✅ All text |
| `--accent` `#d2f8a5` | 16.7 | ✅ All text |
| `--warning` `#f4ce80` | 13.2 | ✅ |
| `--danger-text` `#ff9c8d` | 9.8 | ✅ |
| `--danger` `#ff826e` | 8.2 | ✅ |
| `--muted` `#a2a2a0` | 7.7 | ✅ |
| `--subtle` `#929290` | 6.4 | ✅ |
| `#858583` | 5.4 | ✅ (AA) |
| `--dim` `#777775` | 4.4 | ⚠️ Fails AA for normal text. Use only for decorative marks such as the `+` crosshairs. |
| `#696968`, `#656563` | 3.4–3.6 | ❌ Decorative only. Never use for information. |
| `--on-primary` on `--primary` | 15.4 | ✅ |
| `--on-primary` on `--accent` | 15.9 | ✅ |
| `--line` `#2c2c2c` | 1.4 | OK for dividers. Controls also need a visible label or icon. |

**Bench rule:** operators read this screen at arm's length with gloves on. Give any text that shows robot state, a measurement or a warning at least `--subtle` contrast and 11px size. The export's 9px mono captions are too small for status. Keep 9px only for decorative metadata.

---

## 3. Typography

### 3.1 Families

| Token | Family | Weights used | Where |
|---|---|---|---|
| `--sans` | **Inter Tight**, then `"Helvetica Neue", Arial, sans-serif` | 400, 500, 600, 650, 700, 750, 800 | Headings, numerals, body, inputs |
| `--mono` | **Geist Mono**, then `monospace` | 400 (500, 600 loaded) | Every label, caption, chip, coordinate and button label on primary buttons |

The export loads both fonts from Google Fonts. The LabAgent console runs on `127.0.0.1` at a lab bench and may be **offline**, so self-host the `.woff2` files under `static/fonts/`. Both fonts are SIL Open Font License, which allows this. Keep the fallbacks.

### 3.2 Type scale

| Role | Family | Size | Weight | Line height | Tracking | Example |
|---|---|---|---|---|---|---|
| Hero display | sans | `clamp(68px, 8.9vw, 151px)` | 750 | 0.79 | −0.086em | `LIQUID / TRANSFER.` |
| Big numeral | sans | `clamp(52px, 9.6vh, 88px)` | 700 | 0.83 | −0.093em | `01` |
| Volume numeral | sans | `clamp(46px, 8vh, 76px)` | 700 | 0.95 | −0.093em | `20` |
| Dialog title | sans | 39px | 700 | 1.04 | −0.055em | `Confirm 20 mL.` |
| Wordmark | sans | 34px | 800 | 1 | −0.072em | `HEBBIAN®` |
| Numeral unit | sans | `clamp(20px, 3.3vh, 32px)` / 18px | 500 | — | −0.06em | `/ 06`, `mL` |
| Command input | sans | 19px | 500 | 1.25 | 0 | `Ask Hebbian anything…` |
| Section title | sans | 15px | 650 | 1 | +0.035em, UPPERCASE | `LIVE FEED` |
| Body | sans | 14–15px | 400–500 | 1.15–1.45 | 0 | Dialog copy, step names |
| Button (secondary) | sans | 12px | 400 | — | 0 | `Pause` |
| Mono label | mono | 10px | 400 | — | +0.07em, UPPERCASE text | `SYSTEM ONLINE`, `[01]` |
| Mono micro | mono | 9px | 400 | — | +0.07em | `DEMO CAMERA · STILL IMAGE` |

Patterns:
- **Large sans type has negative tracking. Small mono type has positive tracking.** Never swap them.
- Use `font-variant-numeric: tabular-nums` for every changing number, such as clocks, coordinates, volumes and counts, so the digits don't jitter.
- A secondary unit beside a big number is a lighter grey (`#858583` or `#91918f`). It is not smaller weight of the same colour.
- Write mono labels in **uppercase in the source text**, as the export does, not with `text-transform`. The exception is `.section-head h2`, which uses `text-transform: uppercase`.

---

## 4. Layout, spacing and shape

### 4.1 Shell (desktop)

```
┌──────────────────────────── topbar 68px ────────────────────────────┐
│ WORDMARK          [ CENTER LABEL ]              ● STATUS   [⚙]     │
├──────────────────────── workspace 1fr ──────────────┬───────────────┤
│  STAGE (main-column row 1, 1fr)                     │ [01] panel    │ 1.15fr
│   overlays: top-left id · top-right mode chip       ├───────────────┤
│   hero type · 3D canvas / camera · bottom readouts  │ [02] panel    │ 0.9fr
├─────────────────────────────────────────────────────┤               │
│  COMMAND BAR (82px)                                 ├───────────────┤
│  [+]  LABEL / big input                      [↗]    │ [03] panel    │ 1fr
├──────────────────────────── footer 37px ────────────┴───────────────┤
│ ∿ PRODUCT / V.01          NO HARDWARE CONNECTED          ⓘ CONTROLS │
└─────────────────────────────────────────────────────────────────────┘
```

- `.shell`: `height: 100dvh; min-height: 700px; grid-template-rows: 68px minmax(0,1fr) 37px; padding-inline: clamp(24px, 2.78vw, 46px)`.
- `.workspace`: `grid-template-columns: minmax(0, 2.55fr) minmax(294px, 1fr)`.
- Panels are divided by **1px `--line` rules**, not gaps or cards. The right column has `border-left`, and each panel after the first has `border-top`.
- The stage content runs flush to the left edge of the shell padding. The overlays sit `23px` from the right.

### 4.2 Breakpoints

| Query | Change |
|---|---|
| `max-height: 785px` and `min-width: 761px` | Compact: shorter header (57px), command bar 67px, smaller hero, tighter panels |
| `max-width: 1080px` | Hide the orbit hint, pull 3D canvas left, overlays 15px from edge |
| `max-width: 760px` | **Single column.** Page scrolls, stage height `min(74vw, 560px)`, panels stack with Procedure first, then Volume, then Feed. Hide the header label. |
| `max-width: 380px` | Smaller mono and input text |
| `prefers-reduced-motion` | All animations and transitions effectively off. 3D arm snaps instead of easing. |

### 4.3 Spacing

The export uses hand-tuned pixel values, mostly 3–23px. When adding UI, use this scale and pick the nearest step:

`2 · 4 · 6 · 8 · 10 · 12 · 16 · 18 · 24 · 32 · 46` px

Common uses: gap between chip/icon and text is 7–9px. Gap between buttons is 5–6px. Panel padding is `18px 0 16px clamp(17px, 1.7vw, 25px)`. Space between a section head and its content is `clamp(10px, 1.45vh, 16px)`.

### 4.4 Shape and depth

- **Border radius: 0** on everything: buttons, inputs, popovers, dialogs, camera frame and the slider thumb. The only exception is status dots (`50%`).
- **No drop shadows.** Depth comes from 1px borders and `--surface-*` steps. There are only two glows: the live dot (`0 0 9px --accent-glow`) and the current progress segment (`0 0 7px #eeeeee42`).
- Modal scrim is `#000a`. Camera images get a top and bottom dark gradient so the overlay text stays readable.

---

## 5. Iconography

- Set: **[lucide](https://lucide.dev)**, from `lucide-react` in the export, ISC licence.
- Sizes are 13–17px in chrome and 19–23px for primary controls. Use the default stroke. Icons inherit `currentColor`.
- Icons used: `Activity, ArrowDown, ArrowDownRight, ArrowUpRight, Check, ChevronDown, CircleHelp, Crosshair, Expand, History, Maximize2, Minus, Pause, Play, Plus, RotateCcw, ScanLine, Settings2, Square, X`.
- `ArrowUpRight` (↗) is the "go / commit" glyph on primary actions.
- LabAgent's vanilla console draws its icons from SVG path strings in `static/bench.js` (`glyphs`). To match the design, replace those paths with lucide's paths. Copy each SVG `d` from lucide.dev and keep the `stroke-width` near 2. Suggested mapping: `camera → Video`, `mic → Mic`, `book → BookOpen`, `tune → Settings2`, `refresh → RotateCcw`, `plus → Plus`, `focus → ScanLine`, `path → Route`, `lock → Lock`, `stop → Square` (or `OctagonX`). Keep the custom `arm` glyph, because lucide has no robot arm.

---

## 6. Components

Each entry gives the export's class name, its anatomy and its states.

### 6.1 Topbar (`.topbar`)
- 3-column grid: **wordmark** (`.wordmark`, with `<sup>®</sup>`), **centre label** (`.header-label.mono`, `[ ROBOTIC LIQUID HANDLING ]`), **actions** (`.header-actions`).
- **System status** (`.system.mono`): a 6px dot plus a label. The dot is `--accent` with a glow. With `.fault` it turns `--danger` and the label becomes `SYSTEM FAULT`.
- Settings is a ghost `.icon-btn.settings` with a left divider.

### 6.2 Stage (`.simulation`)
- Full-bleed area with the stage gradient. `.expanded` makes it `position: fixed; inset: 0`, and Esc exits.
- **Overlays**, all mono and `pointer-events: none` except the action buttons:
  - `.sim-top`: crosshair icon, `DIGITAL TWIN / HB–01` (the slash is `#656563`), and on the right the **mode chip** `.sim-mode`: bordered, `--surface-1`, grey dot, `SIMULATION MODE`.
  - `.hero-type`: two-line display text behind the 3D canvas. The second line is indented `0.47em` and ends with a grey full stop.
  - `.scene-marker`: `+` crosshairs at mid-height on the left and right edges.
  - `.scene-copy`: figure caption at bottom left (`FIG. 01 — HB–01 / 6-AXIS LIQUID HANDLING / PRECISION IN MOTION`).
  - `.sim-bottom`: `[ SIMULATION ]` and X/Y/Z coordinates, a centred orbit hint, and on the right `.sim-actions` (reset camera and expand, ghost buttons with `--surface-1` fill).
- **3D canvas** (`.robot-canvas`, `RobotScene.tsx`): see §8.

### 6.3 Command bar (`.command-area` / `.command`)
- Left: a square ghost button that toggles history. It shows `+`, or a `History` icon when open.
- Middle: `.command-field`, a 9px mono label (`COMMAND TERMINAL`) above a 19px borderless input. The label turns `--accent` on `:focus-within`.
- Right: `.send-btn`, a 40px bone square with an `ArrowUpRight` icon. It turns lime on hover.
- **History popover** (`.popover.history`): opens above the bar. It has a mono head with a close button, and `.entry` rows with a mono role label (`OPERATOR` / `HEBBIAN`) above the text.

### 6.4 Section head (`SectionTitle` → `.section-head`)
- `[NN]` mono index in `#8d8d89`, then a 15px uppercase title, with an optional element on the right: a status chip, a toggle, or a limits caption.

### 6.5 Live feed panel (`.instrument.feed`)
- `.feed-status` chip: 5px dot and mono label. Variants: default `--accent` (`DEMO`), `.connecting` `--warning`, `.disconnected` grey.
- `.camera-view`: `aspect-ratio: 1.9`, 1px `#383838` border, image with `brightness(.79) contrast(1.08)`, and a top and bottom gradient. `.camera-overlay` holds `CAM 01` and a running `HH:MM:SS` clock in mono 9px. `.camera-expand` is a 27px button at bottom right. The no-signal state is `.camera-off`: a centred `ScanLine` icon and mono text.
- `.feed-caption`: a small square bullet, the source description, and the channel.

### 6.6 Procedure panel (`.instrument.procedure`)
- `.progress-numbers`: the big current step `01` and `/ 06` in grey.
- `.segments`: a 6-column grid of 3px bars. States: empty `#303030`, `.done` `#a7a7a3`, `.current` `#ededeb` with glow, `.failed` `--danger`.
- `.progress-caption`: a status dot (`.caption-dot.{running|complete|paused|fault}`), the step name, and on the right a mono state (`RUNNING`, `DONE`, `PAUSED`…). It has `aria-live="polite"`.
- `.operating`: Pause/Resume and Stop secondary buttons. They appear only while the procedure is active.
- `.step-list` popover: a numbered list with per-step state (`Done ✓`, `Current`, `Pending`, `Failed ✕`, `Stopped`). The current step has `aria-current="step"`.

### 6.7 Volume panel (`.instrument.volume`)
- Head aside: limits caption `01–50 mL`.
- `.volume-editor`: a `−` and `+` 34px ghost stepper around a big numeric `<input>`. The input auto-sizes by character count and has an `mL` unit.
- `.volume-range`: a custom slider with a 1px track, filled up to `--range-fill`, and a 5×9px square thumb.
- `.volume-meta`: `DISPENSED` and a live value. An invalid input turns the label into `ENTER 1–50 mL` in `--danger-text`.
- The full-width **primary** `PREPARE TRANSFER ↗` button.

### 6.8 Dialog (`.overlay` > `.dialog`)
- Scrim `#000a`. The panel is `--surface-1` with a 1px border, max 455px wide, or 780px for the camera dialog.
- It has a mono bracketed head (`[ TRANSFER REVIEW ]`) with a close button, a 39px title, muted body text, and right-aligned actions (secondary then primary).
- Behaviour: focus moves into the dialog and is trapped there. Esc and a scrim click close it, and focus returns to the opener.
- `.review-route`: `SOURCE / VESSEL A ↘ RECEIVING / VESSEL B` between hairlines. This is the pattern for "confirm what will physically happen".
- `.settings-options`: label and control rows separated by hairlines.

### 6.9 Footer (`.footer`)
- 3-column mono 9px row: product/version, centre system notice, and a right-hand help button.

### 6.10 Focus
- Global: `outline: 1px solid var(--accent); outline-offset: 3px` on `a, button, input, select, textarea, summary, [role=button]` with `:focus-visible`.

---

## 7. Motion

- UI transitions: `0.18s` on `color`, `background` and `border` only. Nothing slides or bounces.
- The 3D arm eases toward each pose with `1 − e^(−6·dt)`. It holds still when paused, stopped or faulted.
- The 3D view renders only when something changes (`dirty || moving`). Keep that behaviour, so an idle console doesn't spin the GPU.
- Honour `prefers-reduced-motion` everywhere. The export does this with a global rule and in the 3D code.

---

## 8. 3D scene (`RobotScene.tsx`)

- three.js `WebGLRenderer` with `ACESFilmicToneMapping` at exposure 1.23. An orthographic camera with `OrbitControls`: no pan, zoom 0.7–2.15, polar angle 0.3–1.52.
- Lighting is an image-based "studio" made of emissive panels through `PMREMGenerator`, plus a key light, a rim light and a hemisphere light.
- Materials: `metal` (physical, iridescent), `satin`, `black`, `bright` (lime emissive `#e1ff9c` ring, the 3D form of `--accent`), `glass`, `fluid`.
- The arm is procedural: base, swivel, two links, elbow and wrist joints, and a pipette tool. **Two-link inverse kinematics** moves the tool tip to a target. Six poses map to the six procedure steps. Vessel fill levels are driven by `collected` and `measured`.
- Fallback: if WebGL fails, it shows `/hebbian-camera.webp` with a `STATIC VIEW · WEBGL UNAVAILABLE` note.
- It is a **simulation of a generic 6-axis arm, not the SO-101.** Don't present it as the real robot's state unless real joint feedback drives it. See HANDOVER §5.

---

## 9. Voice and copy

- Labels are mono, UPPERCASE, and often bracketed: `[ SYSTEM CONFIGURATION ]`, `[01]`.
- Sentences are short and plain: "Review the source and destination before starting the simulated transfer."
- Always say whether something is real, simulated or a demo: `DEMO CAMERA · STILL IMAGE`, `NO HARDWARE CONNECTED`, "simulation only".
- Units have a space before them: `20 mL`, `0.0 mL`. Clocks use `HH:MM:SS`. Coordinates use fixed width (`064.2`).
- LabAgent's existing safety copy wins over the design's copy wherever they conflict. That includes "Stop applies to LabAgent motion. Use the physical cutoff for emergencies."

---

## 10. Drop-in tokens for `static/bench.css`

Paste this block in place of the current `:root` in `static/bench.css`. The aliases at the bottom map the **old** variable names to the new palette, so existing rules keep working while you restyle them one by one. Delete each alias once nothing uses it.

```css
:root {
  color-scheme: dark;
  /* surfaces */
  --bg: #0a0a0a;
  --surface-1: #101010;
  --surface-2: #141414;
  --surface-hover: #202020;
  --surface-hover-2: #292929;
  --stage: radial-gradient(ellipse at 64% 64%, #1b1c1e 0%, #101011 40%, #0a0a0a 70%);
  /* lines */
  --line: #2c2c2c;
  --line-control: #383838;
  --line-hover: #414141;
  /* text */
  --fg: #eaeae7;
  --muted: #a2a2a0;
  --subtle: #929290;
  --dim: #777775;          /* decorative only */
  /* actions */
  --primary: #e8e8e4;
  --on-primary: #111111;
  --accent: #d2f8a5;
  --accent-glow: #c8f69555;
  /* status */
  --danger: #ff826e;
  --danger-text: #ff9c8d;
  --warning: #f4ce80;
  --neutral-status: #92928e;
  /* type */
  --sans: "Inter Tight", "Helvetica Neue", Arial, sans-serif;
  --mono: "Geist Mono", ui-monospace, monospace;
  /* motion */
  --t: .18s;

  /* legacy aliases for the old light theme, remove when unused */
  --ink: var(--fg);
  --blue: var(--accent);
  --teal: var(--accent);
}
```

Note that `--muted` and `--line` already exist in the old theme with light-mode values. The block above replaces them, so check every rule that uses them.

---

## 11. How to use and extend this system

**Adding a new screen or component**
1. Start from an existing pattern: a section head and hairline panel for groups, a big numeral and mono caption for a measurement, a dialog with a review route for anything that moves the arm.
2. Use only the tokens in §2–§4. If you need a new colour, add it to §2.1 with its role and contrast ratio before using it.
3. Use one primary action per view. Use lime only for state.
4. Check it at 1600×900, 1280×720 (compact height), 760px and 390px wide. Check it with reduced motion on.

**Checking contrast.** Run this from the repo root and add any new pair:

```bash
python3 - <<'EOF'
def L(h):
    c=[int(h[i:i+2],16)/255 for i in (0,2,4)]
    c=[x/12.92 if x<=0.03928 else ((x+0.055)/1.055)**2.4 for x in c]
    return 0.2126*c[0]+0.7152*c[1]+0.0722*c[2]
def cr(a,b): a,b=L(a),L(b); return (max(a,b)+.05)/(min(a,b)+.05)
for fg,bg in [("eaeae7","0a0a0a"),("929290","0a0a0a"),("111111","e8e8e4")]:
    print(fg,bg,round(cr(fg,bg),2))   # need ≥4.5 for text, ≥3 for large text/UI
EOF
```

**Changing the design itself**
1. Make the change in Figma Make, export the code again, and replace `design/figma-make/`. Keep the `.figma/` folder and leave out `node_modules/`, `dist/` and Figma's `AGENTS.md`/`CLAUDE.md`.
2. Diff `design/figma-make/src/index.css` against the old one and update the tables in this file to match.
3. Then update `static/bench.css` (see HANDOVER). This file and the CSS must not drift apart.

**Known weak spots worth improving**
- The 9px mono captions are too small for a bench screen. Raise anything that carries state to 11px or more.
- `--dim`, `#696968` and `#656563` fail contrast. Keep them decorative.
- The JS bundle is 838 KB because of three.js. Lazy-load the 3D view if it is kept.
- Fonts load from Google, so self-host them for offline benches.
- At 420px wide the reference render clips right-hand items in the header and stage overlays (`SYSTEM ONLINE`, `SIMULATION MODE`, the `+` stepper). Fix horizontal overflow before shipping the mobile layout.
