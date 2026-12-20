// LabAgent pour console: phone view, calibration, preset runs. Esc always stops the arm.
const $ = id => document.getElementById(id);
let state = null, selected = null, frameBusy = false, lastSeq = null;

async function api(path, body) {
  const r = await fetch("/api/" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: {"X-LabAgent": "1", "Content-Type": "application/json"},
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(path === "stop" ? 6000 : 4000),
  });
  const data = await r.json();
  if (!r.ok) throw Error(typeof data.detail === "string" ? data.detail : "Request refused.");
  return data;
}
let toastTimer;
function toast(text) {
  clearTimeout(toastTimer);
  $("toast").textContent = text; $("toast").hidden = false;
  toastTimer = setTimeout(() => $("toast").hidden = true, 6000);
}
async function act(path, body) {
  try { render(await api(path, body ?? {})); } catch (e) { toast(e.message); }
}

// Stop: always visible, always enabled, also on Esc from anywhere on the page.
async function stop() {
  $("stop").classList.add("pressed");
  try { render(await api("stop", {})); toast("Stopped. The arm holds where it is."); }
  catch (e) { toast(e.message + " Use the physical cutoff."); }
  finally { setTimeout(() => $("stop").classList.remove("pressed"), 300); }
}
$("stop").onclick = stop;
document.addEventListener("keydown", e => { if (e.key === "Escape") stop(); });

$("calibrate").onclick = () => act("calibrate");
$("continue").onclick = () => act("continue");
$("start").onclick = () => selected && act("start", {preset: selected});

const LABELS = {idle: "Ready", calibrating: "Calibrating", running: "Running", stopped: "Stopped",
  done: "Done", error: "Needs attention"};

function steps(list, el) {
  el.hidden = !list.length;
  el.replaceChildren(...list.map(s => {
    const li = document.createElement("li");
    li.className = s.status; li.textContent = s.label;
    return li;
  }));
}
function mm(v) { return v == null ? "—" : Math.round(v) + " mm"; }
function deg(v) { return v == null ? "—" : (Math.abs(v) < 0.5 ? "0" : (v > 0 ? "+" : "") + v.toFixed(0)) + "°"; }

function render(s) {
  state = s;
  const busy = s.busy;
  $("mode").textContent = LABELS[s.mode] || s.mode;
  $("mode").className = "pill " + s.mode;
  $("message").textContent = s.message;
  $("log").replaceChildren(...s.log.slice(-5).reverse().map(l => {
    const li = document.createElement("li");
    const t = document.createElement("time"); t.textContent = l.t;
    li.append(t, " " + l.text); return li;
  }));
  // Prompt: the one thing the operator needs to do now.
  $("prompt").hidden = !s.prompt;
  if (s.prompt) {
    $("promptText").textContent = s.prompt.text;
    $("continue").hidden = !s.prompt.action;
    $("continue").textContent = s.prompt.action || "Continue";
  }
  // Calibration
  const cal = s.calibration;
  $("calState").textContent = cal ? `Calibrated ${cal.when.slice(11)} · ±${cal.residual_mm} mm` : "Not calibrated";
  $("calState").classList.toggle("ok", !!cal);
  $("calibrate").textContent = cal ? "Recalibrate" : "Start calibration";
  $("calibrate").disabled = busy;
  steps(s.mode === "calibrating" || (!s.preset && s.steps.length) ? s.steps : [], $("calSteps"));
  // Modes
  if (!selected && s.presets.length) selected = s.presets[0].id;
  if ($("modes").childElementCount !== s.presets.length) {
    $("modes").replaceChildren(...s.presets.map(p => {
      const b = document.createElement("button");
      b.type = "button"; b.dataset.id = p.id; b.setAttribute("role", "radio"); b.textContent = p.name;
      b.onclick = () => { selected = p.id; render(state); };
      return b;
    }));
  }
  for (const b of $("modes").children) {
    b.setAttribute("aria-checked", String(b.dataset.id === selected));
    b.disabled = busy;
  }
  $("start").disabled = busy || !cal || !s.phone.online || !selected;
  $("start").title = !cal ? "Calibrate first" : !s.phone.online ? "Waiting for the phone camera" : "";
  steps(s.preset && s.mode !== "calibrating" ? s.steps : [], $("runSteps"));
  // Readings
  const r = s.view?.readings || {};
  const ids = Object.keys(r).sort();
  [1, 2].forEach((n, k) => {
    const v = r[ids[k]];
    $("gap" + n).textContent = v ? mm(v.distance_mm) : "—";
    $("tilt" + n).textContent = v ? deg(v.tilt) : "—";
  });
  $("phoneState").textContent = s.sim ? "Simulated phone" : s.phone.online ? "Phone camera · live" : "Phone camera · offline";
  $("phoneState").classList.toggle("on", s.phone.online);
  $("waiting").hidden = s.phone.online;
  paint();
}

// Phone frames
async function frame() {
  if (frameBusy || document.hidden || !state?.phone.online) return;
  frameBusy = true;
  let bitmap;
  try {
    const r = await fetch("/api/phone-frame", {headers: {"X-LabAgent": "1"}, cache: "no-store",
      signal: AbortSignal.timeout(1500)});
    if (!r.ok) return;
    const seq = r.headers.get("X-Phone-Seq");
    if (seq === lastSeq) return;
    bitmap = await createImageBitmap(await r.blob());
    const c = $("phone");
    if (c.width !== bitmap.width || c.height !== bitmap.height) { c.width = bitmap.width; c.height = bitmap.height; }
    c.getContext("2d").drawImage(bitmap, 0, 0);
    lastSeq = seq;
  } catch { /* next tick */ }
  finally { bitmap?.close(); frameBusy = false; }
}

// Overlay: tags, names, and the line from the gripper to where it should go.
const COLORS = {Gripper: "#d2f8a5"};
function paint() {
  const o = $("overlay"), c = $("phone"), v = state?.view;
  if (o.width !== c.width || o.height !== c.height) { o.width = c.width; o.height = c.height; }
  const ctx = o.getContext("2d");
  ctx.clearRect(0, 0, o.width, o.height);
  if (!v?.online || !v.tags || v.size[0] !== o.width) return;
  const rect = o.getBoundingClientRect();
  const ui = rect.width ? Math.max(1, o.width / rect.width) : 1;
  ctx.lineWidth = 2.5 * ui; ctx.font = `600 ${14 * ui}px InterTight, system-ui, sans-serif`;
  for (const t of v.tags) {
    const col = COLORS[t.name] || "#7fd4ff";
    ctx.strokeStyle = col; ctx.beginPath();
    t.corners.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath(); ctx.stroke();
    const [x, y] = t.corners[0];
    const text = t.name + (t.tilt != null && t.name !== "Gripper" ? ` · ${deg(t.tilt)}` : "");
    ctx.lineWidth = 4 * ui; ctx.strokeStyle = "#000c"; ctx.strokeText(text, x, y - 8 * ui);
    ctx.fillStyle = col; ctx.fillText(text, x, y - 8 * ui); ctx.lineWidth = 2.5 * ui;
  }
}

setInterval(async () => {
  try { render(await api("state")); }
  catch { $("mode").textContent = "Server offline"; $("mode").className = "pill error"; }
}, 400);
setInterval(frame, 120);
