import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  Activity,
  ArrowDown,
  ArrowDownRight,
  ArrowUpRight,
  Check,
  ChevronDown,
  CircleHelp,
  Crosshair,
  Expand,
  History,
  Maximize2,
  Minus,
  Pause,
  Play,
  Plus,
  RotateCcw,
  ScanLine,
  Settings2,
  Square,
  X,
} from "lucide-react";
import RobotScene from "./RobotScene";

const STEPS = [
  "Positioning arm",
  "Aligning instrument",
  "Collecting liquid",
  "Moving to target vessel",
  "Dispensing liquid",
  "Returning to home position",
];
const DURATIONS = [2.1, 1.8, 2.3, 2.1, 4.5, 2.4];
const LIMITS = { min: 1, max: 50, step: 1 };
const TOTAL = DURATIONS.reduce((a, b) => a + b, 0);
const STARTS = DURATIONS.map((_, i) => DURATIONS.slice(0, i).reduce((a, b) => a + b, 0));
const pad = (n: number) => String(n).padStart(2, "0");
const clock = (n: number) =>
  `${pad(Math.floor(n / 3600))}:${pad(Math.floor(n / 60) % 60)}:${pad(n % 60)}`;
const clamp = (n: number) => Math.max(0, Math.min(1, n));
const valid = (v: string) =>
  /^\d+$/.test(v.trim()) && Number(v) >= LIMITS.min && Number(v) <= LIMITS.max;

type Status = "ready" | "running" | "paused" | "complete" | "stopped" | "fault";
type Feed = "demo" | "connecting" | "disconnected";
type Entry = { role: string; text: string };

function SectionTitle({
  n,
  children,
  aside,
}: {
  n: string;
  children: ReactNode;
  aside?: ReactNode;
}) {
  return (
    <div className="section-head">
      <h2>
        <span className="mono section-index">[{n}]</span>
        {children}
      </h2>
      {aside}
    </div>
  );
}

export default function App() {
  const [draft, setDraft] = useState("20");
  const [review, setReview] = useState<number | null>(null);
  const [batch, setBatch] = useState(20);
  const [status, setStatus] = useState<Status>("ready");
  const [time, setTime] = useState(0);
  const [command, setCommand] = useState("");
  const [history, setHistory] = useState<Entry[]>([]);
  const [open, setOpen] = useState<"history" | "settings" | "camera" | "help" | null>(null);
  const [procedure, setProcedure] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [cameraReset, setCameraReset] = useState(0);
  const [feed, setFeed] = useState<Feed>("demo");
  const [uptime, setUptime] = useState(0);
  const dialog = useRef<HTMLElement>(null);
  const modalVisible = review !== null || (open !== null && open !== "history");
  const active = status === "running" || status === "paused";
  const blocked = active || status === "fault";
  const phase = STARTS.reduce((current, start, index) => (time >= start ? index : current), 0);
  const phaseTime = time - STARTS[phase];
  const measured = batch * clamp((time - STARTS[4] - 0.8) / (DURATIONS[4] - 0.8));
  const collected = batch * clamp((time - STARTS[2] - 0.6) / (DURATIONS[2] - 0.6)) - measured;
  const isValid = valid(draft);
  const feedLabel = feed === "demo" ? "DEMO" : feed === "connecting" ? "CONNECTING" : "OFFLINE";

  useEffect(() => {
    if (feed === "connecting") {
      const id = window.setTimeout(() => {
        setFeed("demo");
        setUptime(0);
      }, 1100);
      return () => clearTimeout(id);
    }
    if (feed !== "demo") return;
    const id = window.setInterval(() => setUptime((t) => t + 1), 1000);
    return () => clearInterval(id);
  }, [feed]);

  useEffect(() => {
    if (status !== "running") return;
    const startAt = performance.now() - time * 1000;
    const id = window.setInterval(() => {
      const next = Math.min(TOTAL, (performance.now() - startAt) / 1000);
      setTime(next);
      if (next >= TOTAL) {
        clearInterval(id);
        setStatus("complete");
        setHistory((h) => [
          ...h,
          { role: "HEBBIAN", text: `Procedure complete. ${batch} mL dispensed in simulation.` },
        ]);
      }
    }, 50);
    return () => clearInterval(id);
    // Each run or resume anchors its own clock at the current accumulated time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, batch]);

  useEffect(() => {
    const close = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setOpen(null);
        setReview(null);
        setExpanded(false);
      }
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, []);

  useEffect(() => {
    if (!modalVisible || !dialog.current) return;
    const previous = document.activeElement;
    const node = dialog.current;
    const controls = () => [
      ...node.querySelectorAll<HTMLElement>("button:not(:disabled), select:not(:disabled)"),
    ];
    controls()[0]?.focus();
    const containFocus = (event: KeyboardEvent) => {
      if (event.key !== "Tab") return;
      const items = controls();
      const next = event.shiftKey ? items.at(-1) : items[0];
      const edge = event.shiftKey ? items[0] : items.at(-1);
      if (document.activeElement === edge || !node.contains(document.activeElement)) {
        event.preventDefault();
        next?.focus();
      }
    };
    node.addEventListener("keydown", containFocus);
    return () => {
      node.removeEventListener("keydown", containFocus);
      if (previous instanceof HTMLElement) previous.focus();
    };
  }, [modalVisible]);

  function prepare(value: number) {
    setReview(value);
    setOpen(null);
  }
  function start() {
    if (review === null || blocked) return;
    setBatch(review);
    setDraft(String(review));
    setTime(0);
    setStatus("running");
    setReview(null);
    setHistory((h) => [
      ...h,
      {
        role: "HEBBIAN",
        text: `Confirmed: simulate ${review} mL from source A to receiving vessel B.`,
      },
    ]);
  }
  function stop() {
    setStatus("stopped");
    setHistory((h) => [
      ...h,
      {
        role: "HEBBIAN",
        text: `Procedure stopped. ${measured.toFixed(1)} mL dispensed in simulation.`,
      },
    ]);
  }
  function send(e: FormEvent) {
    e.preventDefault();
    const text = command.trim();
    if (!text) return;
    setCommand("");
    setHistory((h) => [...h, { role: "OPERATOR", text }]);
    const match = text.match(
      /^\s*(?:please\s+)?transfer\s+(\d+(?:\.\d+)?)\s*(?:ml|milliliters?)\b\s*(?:(?:to|into)\s+(?:the\s+)?(?:receiving vessel(?:\s+b)?|vessel\s+b))?\s*[.!]?\s*$/i,
    );
    let reply = "Try “Transfer 20 mL” or “status”. This terminal only controls the simulation.";
    if (match) {
      if (!valid(match[1]))
        reply = `Enter a whole volume between ${LIMITS.min} and ${LIMITS.max} mL.`;
      else if (blocked)
        reply =
          "A new transfer is unavailable while the current procedure is active or the simulator is in a fault state.";
      else {
        prepare(Number(match[1]));
        return;
      }
    } else if (/^status\s*[?!.]?$/i.test(text))
      reply = `${status.toUpperCase()} · ${measured.toFixed(1)} mL dispensed · simulation only.`;
    setHistory((h) => [...h, { role: "HEBBIAN", text: reply }]);
    setOpen("history");
  }
  function stepVolume(direction: number) {
    setDraft(
      String(
        Math.min(
          LIMITS.max,
          Math.max(LIMITS.min, (isValid ? Number(draft) : LIMITS.min) + direction * LIMITS.step),
        ),
      ),
    );
  }

  const progressLabel =
    status === "complete"
      ? "Transfer complete"
      : status === "stopped"
        ? "Procedure stopped"
        : status === "fault"
          ? "Simulated hardware fault"
          : STEPS[phase];
  const cameraView = (
    <>
      {feed === "demo" ? (
        <img
          src="/hebbian-camera.webp"
          alt="Demo camera still of a robotic arm over two glass vessels"
        />
      ) : (
        <div className="camera-off mono">
          <ScanLine size={23} />
          {feed === "connecting" ? "ESTABLISHING DEMO FEED" : "NO CAMERA SIGNAL"}
        </div>
      )}
      <div className="camera-overlay mono">
        <span>CAM 01</span>
        <span>{feed === "demo" ? clock(uptime) : "--:--:--"}</span>
      </div>
    </>
  );

  return (
    <div className="shell">
      <header className="topbar">
        <div className="wordmark">
          HEBBIAN<sup>®</sup>
        </div>
        <div className="header-label mono">[ ROBOTIC LIQUID HANDLING ]</div>
        <div className="header-actions">
          <div className={`system mono ${status === "fault" ? "fault" : ""}`}>
            <i />
            {status === "fault" ? "SYSTEM FAULT" : "SYSTEM ONLINE"}
          </div>
          <button
            className="icon-btn settings"
            onClick={() => setOpen("settings")}
            aria-label="Settings"
          >
            <Settings2 size={17} />
          </button>
        </div>
      </header>

      <main className="workspace">
        <div className="main-column">
          <section
            className={`simulation ${expanded ? "expanded" : ""}`}
            aria-label="Robotic arm simulation"
          >
            <div className="sim-top mono">
              <span>
                <Crosshair size={14} /> DIGITAL TWIN <b>/</b> HB–01
              </span>
              <span className="sim-mode">
                <i /> SIMULATION MODE
              </span>
            </div>
            <div className="hero-type">
              <div className="hero-first">LIQUID</div>
              <div className="hero-second">
                TRANSFER<span>.</span>
              </div>
            </div>
            <RobotScene
              phase={active ? phase : -1}
              elapsed={phaseTime}
              measured={measured}
              collected={collected}
              reset={cameraReset}
              hold={status === "paused" || status === "stopped" || status === "fault"}
            />
            <div className="scene-marker marker-left" aria-hidden="true">
              +
            </div>
            <div className="scene-marker marker-right" aria-hidden="true">
              +
            </div>
            <div className="scene-copy mono">
              <span>FIG. 01 — HB–01</span>
              <span>6-AXIS LIQUID HANDLING</span>
              <span className="scene-copy-muted">PRECISION IN MOTION</span>
            </div>
            <div className="sim-bottom mono">
              <div className="sim-id">
                <span>[ SIMULATION ]</span>
                <small>
                  X {active ? (120.4 + phase * 6.2).toFixed(1) : "120.4"} &nbsp; Y 064.2 &nbsp; Z
                  210.0
                </small>
              </div>
              <span className="orbit-hint">
                DRAG TO ORBIT <b>·</b> SCROLL TO ZOOM
              </span>
              <div className="sim-actions">
                <button
                  className="icon-btn"
                  aria-label="Reset camera"
                  title="Reset camera"
                  onClick={() => setCameraReset((v) => v + 1)}
                >
                  <RotateCcw size={15} />
                </button>
                <button
                  className="icon-btn"
                  aria-label={expanded ? "Exit fullscreen" : "Expand simulation"}
                  title={expanded ? "Exit fullscreen" : "Expand simulation"}
                  onClick={() => setExpanded((v) => !v)}
                >
                  {expanded ? <X size={16} /> : <Maximize2 size={15} />}
                </button>
              </div>
            </div>
          </section>

          <div className="command-area">
            {open === "history" && (
              <section className="popover history" aria-label="Conversation history">
                <div className="popover-head mono">
                  COMMAND HISTORY{" "}
                  <button
                    className="icon-btn"
                    onClick={() => setOpen(null)}
                    aria-label="Close history"
                  >
                    <X size={16} />
                  </button>
                </div>
                <div className="history-body">
                  {history.length === 0 ? (
                    <p>No commands yet. Try “Transfer 20 mL”.</p>
                  ) : (
                    history.map((h, i) => (
                      <div className="entry" key={i}>
                        <span className="mono">{h.role}</span>
                        <p>{h.text}</p>
                      </div>
                    ))
                  )}
                </div>
              </section>
            )}
            <form className="command" onSubmit={send}>
              <button
                className="icon-btn history-btn"
                type="button"
                title="Command history"
                aria-label="Command history"
                aria-expanded={open === "history"}
                onClick={() => setOpen(open === "history" ? null : "history")}
              >
                {open === "history" ? <History size={17} /> : <Plus size={19} />}
              </button>
              <div className="command-field">
                <label className="mono" htmlFor="command">
                  COMMAND TERMINAL
                </label>
                <input
                  id="command"
                  value={command}
                  onChange={(e) => setCommand(e.target.value)}
                  placeholder="Ask Hebbian anything…"
                  autoComplete="off"
                />
              </div>
              <button
                className="send-btn"
                type="submit"
                title="Send command"
                aria-label="Send command"
              >
                <ArrowUpRight size={22} />
              </button>
            </form>
          </div>
        </div>

        <aside className="instruments" aria-label="Instrument controls">
          <section className="instrument feed">
            <SectionTitle
              n="01"
              aside={
                <span className={`feed-status mono ${feed}`}>
                  <i />
                  {feedLabel}
                </span>
              }
            >
              Live feed
            </SectionTitle>
            <div className="camera-view">
              {cameraView}
              <button
                className="camera-expand icon-btn"
                onClick={() => setOpen("camera")}
                aria-label="Expand demo camera"
              >
                <Expand size={14} />
              </button>
            </div>
            <div className="feed-caption mono">
              <span>
                <i /> {feed === "demo" ? "DEMO CAMERA · STILL IMAGE" : "DEMO CAMERA"}
              </span>
              <span>CH. 01</span>
            </div>
          </section>

          <section className="instrument procedure">
            <SectionTitle
              n="02"
              aside={
                <button
                  className="icon-btn section-toggle"
                  aria-label="Procedure steps"
                  aria-expanded={procedure}
                  onClick={() => setProcedure((v) => !v)}
                >
                  <ChevronDown size={17} className={procedure ? "flipped" : ""} />
                </button>
              }
            >
              Procedure
            </SectionTitle>
            <div className="progress-numbers">
              <span>{pad(phase + 1)}</span>
              <small>/ 06</small>
            </div>
            <div className="segments" aria-label={`Step ${phase + 1} of 6`}>
              {STEPS.map((step, i) => (
                <i
                  key={step}
                  className={
                    status === "complete" || i < phase
                      ? "done"
                      : i === phase
                        ? status === "fault"
                          ? "failed"
                          : "current"
                        : ""
                  }
                />
              ))}
            </div>
            <div className="progress-caption" aria-live="polite">
              <div>
                <span className={`caption-dot ${status}`} />
                {progressLabel}
              </div>
              <span className="mono progress-state">
                {status === "running"
                  ? "RUNNING"
                  : status === "complete"
                    ? "DONE"
                    : status.toUpperCase()}
              </span>
            </div>
            {active && (
              <div className="operating">
                <button onClick={() => setStatus(status === "paused" ? "running" : "paused")}>
                  {status === "paused" ? <Play size={12} /> : <Pause size={12} />}{" "}
                  {status === "paused" ? "Resume" : "Pause"}
                </button>
                <button className="stop" onClick={stop}>
                  <Square size={11} /> Stop
                </button>
              </div>
            )}
            {procedure && (
              <div className="popover step-list">
                <div className="popover-head mono">
                  PROCEDURE SEQUENCE{" "}
                  <button
                    className="icon-btn"
                    onClick={() => setProcedure(false)}
                    aria-label="Close procedure steps"
                  >
                    <X size={15} />
                  </button>
                </div>
                <ol>
                  {STEPS.map((s, i) => {
                    const state =
                      status === "complete" || i < phase
                        ? "Done"
                        : i === phase
                          ? status === "fault"
                            ? "Failed"
                            : status === "stopped"
                              ? "Stopped"
                              : "Current"
                          : "Pending";
                    return (
                      <li key={s} aria-current={state === "Current" ? "step" : undefined}>
                        <span className="mono">{pad(i + 1)}</span>
                        <span>{s}</span>
                        <small className={`mono ${state.toLowerCase()}`}>
                          {state === "Done" ? (
                            <Check size={12} />
                          ) : state === "Failed" ? (
                            <X size={12} />
                          ) : null}
                          {state}
                        </small>
                      </li>
                    );
                  })}
                </ol>
              </div>
            )}
          </section>

          <section className="instrument volume">
            <SectionTitle
              n="03"
              aside={
                <span className="mono volume-limits">
                  {pad(LIMITS.min)}–{LIMITS.max} mL
                </span>
              }
            >
              Target volume
            </SectionTitle>
            <div className="volume-editor">
              <button
                className="icon-btn adjust"
                onClick={() => stepVolume(-1)}
                aria-label="Decrease volume"
                disabled={blocked || (isValid && Number(draft) <= LIMITS.min)}
              >
                <Minus size={19} />
              </button>
              <div className="volume-number">
                <input
                  aria-label="Target volume in milliliters"
                  aria-invalid={!isValid}
                  disabled={blocked}
                  type="text"
                  inputMode="numeric"
                  maxLength={3}
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  style={{ width: `${Math.max(1, draft.length) * 0.54 + 0.08}em` }}
                />
                <span>mL</span>
              </div>
              <button
                className="icon-btn adjust"
                onClick={() => stepVolume(1)}
                aria-label="Increase volume"
                disabled={blocked || (isValid && Number(draft) >= LIMITS.max)}
              >
                <Plus size={19} />
              </button>
            </div>
            <input
              className="volume-range"
              aria-label="Target volume slider"
              type="range"
              min={LIMITS.min}
              max={LIMITS.max}
              value={isValid ? Number(draft) : LIMITS.min}
              disabled={blocked}
              onChange={(e) => setDraft(e.target.value)}
              style={
                {
                  "--range-fill": `${((isValid ? Number(draft) - LIMITS.min : 0) / (LIMITS.max - LIMITS.min)) * 100}%`,
                } as React.CSSProperties
              }
            />
            <div className="volume-meta mono">
              <span className={!isValid ? "error-text" : ""}>
                {isValid ? "DISPENSED" : `ENTER ${LIMITS.min}–${LIMITS.max} mL`}
              </span>
              <span>{measured.toFixed(1)} mL</span>
            </div>
            <button
              className="prepare-btn mono"
              disabled={!isValid || blocked}
              onClick={() => prepare(Number(draft))}
            >
              PREPARE TRANSFER <ArrowUpRight size={16} />
            </button>
          </section>
        </aside>
      </main>

      <footer className="footer mono">
        <div>
          <Activity size={13} /> HEBBIAN CONTROL INTERFACE{" "}
          <span className="footer-version">/ V.01</span>
        </div>
        <span>NO HARDWARE CONNECTED</span>
        <button onClick={() => setOpen("help")}>
          <CircleHelp size={14} /> CONTROLS
        </button>
      </footer>

      {modalVisible && (
        <div
          className="overlay"
          onClick={() => {
            setOpen(null);
            setReview(null);
          }}
        >
          <section
            className={`dialog ${open === "camera" ? "camera-dialog" : ""}`}
            ref={dialog}
            role="dialog"
            aria-modal="true"
            aria-labelledby="dialog-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="popover-head mono">
              {review !== null
                ? "[ TRANSFER REVIEW ]"
                : open === "camera"
                  ? "[ CAM 01 / DEMO ]"
                  : open === "settings"
                    ? "[ SYSTEM CONFIGURATION ]"
                    : "[ OPERATOR GUIDE ]"}
              <button
                className="icon-btn"
                aria-label="Close dialog"
                onClick={() => {
                  setReview(null);
                  setOpen(null);
                }}
              >
                <X size={18} />
              </button>
            </div>
            {review !== null ? (
              <>
                <h2 id="dialog-title">Confirm {review} mL.</h2>
                <p>Review the source and destination before starting the simulated transfer.</p>
                <div className="review-route mono">
                  <span>SOURCE / VESSEL A</span>
                  <ArrowDownRight size={16} />
                  <span>RECEIVING / VESSEL B</span>
                </div>
                <div className="dialog-actions">
                  <button className="secondary-btn" onClick={() => setReview(null)}>
                    Cancel
                  </button>
                  <button className="prepare-btn mono" onClick={start}>
                    CONFIRM TRANSFER <ArrowUpRight size={16} />
                  </button>
                </div>
              </>
            ) : open === "camera" ? (
              <>
                <h2 id="dialog-title">Demo camera</h2>
                <div className="camera-view">{cameraView}</div>
                <p>This is a representative still, not a live hardware feed.</p>
              </>
            ) : open === "settings" ? (
              <>
                <h2 id="dialog-title">System settings</h2>
                <p>Simulation only. No physical hardware is connected.</p>
                <div className="settings-options">
                  <label>
                    Demo camera{" "}
                    <select value={feed} onChange={(e) => setFeed(e.target.value as Feed)}>
                      <option value="demo">Connected (demo)</option>
                      <option value="connecting">Reconnect</option>
                      <option value="disconnected">Disconnected</option>
                    </select>
                  </label>
                  <label>
                    Hardware fault preview{" "}
                    <button
                      className="secondary-btn"
                      onClick={() => {
                        if (status === "fault") {
                          setStatus("ready");
                          setTime(0);
                        } else setStatus("fault");
                        setOpen(null);
                      }}
                    >
                      {status === "fault" ? "Clear fault" : "Simulate fault"}
                    </button>
                  </label>
                </div>
              </>
            ) : (
              <>
                <h2 id="dialog-title">Operator controls</h2>
                <p>
                  Drag to orbit the robotic arm. Scroll or pinch to zoom. Use the reset icon to
                  restore the original view.
                </p>
                <p>
                  Set a target volume or type “Transfer 20 mL”. Review the transfer before
                  confirming. Pause or stop from the procedure panel.
                </p>
                <button className="secondary-btn guide-close" onClick={() => setOpen(null)}>
                  Return to controls <ArrowDown size={14} />
                </button>
              </>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
