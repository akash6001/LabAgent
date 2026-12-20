// LabAgent pour console: phone view, calibration, preset runs. Esc always stops the arm.
const $ = id => document.getElementById(id);
let state = null, selected = null, frameBusy = false, lastSeq = null, targetFor = null;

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
$("start").onclick = () => {
  const ml = Number($("targetMl").value);
  if (!selected) return;
  if (!(ml > 0 && ml <= 1000)) { toast("Set a target volume between 1 and 1000 mL."); return; }
  act("start", {preset: selected, target_ml: ml});
};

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
function cylinders(s) {
  const ids = new Set();
  for (const p of Object.values(s.presets_full || {})) ids.add(String(p.target));
  for (const t of s.view?.tags || []) if (t.name.startsWith("Cylinder")) ids.add(String(t.id));
  return [...ids].sort((a, b) => a - b);
}
function cylNumber(s, id) { return cylinders(s).indexOf(String(id)) + 1 || "?"; }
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
      b.onclick = () => { selected = p.id; targetFor = null; render(state); };
      return b;
    }));
  }
  for (const b of $("modes").children) {
    b.setAttribute("aria-checked", String(b.dataset.id === selected));
    b.disabled = busy;
  }
  // Target volume: the preset's default until the operator changes it.
  const full = s.presets_full?.[selected];
  if (full && targetFor !== selected) { $("targetMl").value = full.target_ml; targetFor = selected; }
  if (full) {
    const n = cylNumber(s, full.target);
    $("targetLabel").textContent = `Fill cylinder ${n} to`;
  }
  $("targetMl").disabled = busy;
  $("start").disabled = busy || !cal || !s.phone.online || !selected;
  $("start").title = !cal ? "Calibrate first" : !s.phone.online ? "Waiting for the phone camera" : "";
  steps(s.preset && s.mode !== "calibrating" ? s.steps : [], $("runSteps"));
  // Readings
  const r = s.view?.readings || {};
  const ids = Object.keys(r).sort();
  const lv = s.view?.levels || {};
  const cyl = cylinders(s);
  [1, 2].forEach((n, k) => {
    const v = r[cyl[k]];
    $("gap" + n).textContent = v ? mm(v.distance_mm) : "—";
    const l = lv[cyl[k]];
    $("level" + n).textContent = !l ? "—" : l.ml == null ? "empty" : l.ml.toFixed(1) + " mL";
  });
  $("sentBox").hidden = !s.sent?.length;
  $("sent").replaceChildren(...(s.sent || []).slice().reverse().slice(0, 6).map(t => {
    const li = document.createElement("li"); li.textContent = t; return li;
  }));
  mini(s);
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
  for (const [id, l] of Object.entries(v.levels || {})) {
    ctx.strokeStyle = "#ffcb85"; ctx.setLineDash([6 * ui, 4 * ui]); ctx.beginPath();
    l.quad.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath(); ctx.stroke(); ctx.setLineDash([]);
    if (l.line) {
      const [[x1, y1], [x2, y2]] = l.line;
      ctx.strokeStyle = "#7fd4ff"; ctx.lineWidth = 3 * ui;
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke(); ctx.lineWidth = 2.5 * ui;
      const text = l.ml.toFixed(1) + " mL";
      const tx = Math.min(x1, x2) - ctx.measureText(text).width - 10 * ui;
      ctx.lineWidth = 4 * ui; ctx.strokeStyle = "#000c"; ctx.strokeText(text, tx, y1 + 5 * ui);
      ctx.fillStyle = "#7fd4ff"; ctx.fillText(text, tx, y1 + 5 * ui); ctx.lineWidth = 2.5 * ui;
    }
  }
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

// Mini arm view: the arm's last reported pose and the cylinders, from the side and slightly above.
function mini(s) {
  const c = $("mini"), ctx = c.getContext("2d");
  const W = c.width, H = c.height;
  ctx.clearRect(0, 0, W, H);
  const P = ([x, y, z]) => [W * 0.12 + (x * 0.9 + y * 0.45) * 700, H * 0.9 - (z - y * 0.25) * 700];
  const line = (a, b, col, w) => {
    ctx.strokeStyle = col; ctx.lineWidth = w; ctx.beginPath();
    ctx.moveTo(...P(a)); ctx.lineTo(...P(b)); ctx.stroke();
  };
  ctx.lineCap = "round";
  line([-0.05, 0, 0], [0.45, 0, 0], "#2c2c2c", 2);  // bench edge
  // Cylinders at their grasp points, upright
  for (const [id, mmv] of Object.entries(s.view?.cylinders_mm || {})) {
    const g = mmv.map(v => v / 1000);
    line([g[0], g[1], g[2] - 0.06], [g[0], g[1], g[2] + 0.06], "#7fd4ff55", 14);
    ctx.fillStyle = "#7fd4ff"; ctx.font = "600 18px InterTight, sans-serif";
    ctx.fillText(String(cylNumber(s, id)), ...P([g[0] + 0.02, g[1], g[2] + 0.07]));
  }
  const arm = s.arm;
  if (!arm) {
    ctx.fillStyle = "#a2a2a0"; ctx.font = "500 18px GeistMono, monospace";
    ctx.fillText("no arm reading yet", 70, H / 2); return;
  }
  const t = arm.tcp_mm.map(v => v / 1000), sh = [0, 0, 0.11];
  // Two-link elbow-up solution from the shoulder to the tool point.
  const L1 = 0.12, L2 = 0.2, h = Math.hypot(t[0], t[1]), az = Math.atan2(t[1], t[0]);
  const dx = h, dz = t[2] - sh[2], d = Math.min(Math.hypot(dx, dz), L1 + L2 - 1e-6);
  const a = Math.atan2(dz, dx) + Math.acos(Math.max(-1, Math.min(1, (L1 * L1 + d * d - L2 * L2) / (2 * L1 * d))));
  const el = [Math.cos(az) * L1 * Math.cos(a), Math.sin(az) * L1 * Math.cos(a), sh[2] + L1 * Math.sin(a)];
  line([0, 0, 0], sh, "#eaeae7", 9);
  line(sh, el, "#eaeae7", 7);
  line(el, t, "#eaeae7", 6);
  const r = arm.roll_deg * Math.PI / 180, o = 0.012 + 0.02 * arm.opening;
  const jaw = [Math.sin(r) * o, 0, Math.cos(r) * o];
  line([t[0] + jaw[0], t[1], t[2] + jaw[2]], [t[0] + jaw[0] + 0.03, t[1], t[2] + jaw[2]], "#d2f8a5", 4);
  line([t[0] - jaw[0], t[1], t[2] - jaw[2]], [t[0] - jaw[0] + 0.03, t[1], t[2] - jaw[2]], "#d2f8a5", 4);
}
