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
  try { render(await api("stop", {})); toast("Stop requested. Check the arm in person."); }
  catch (e) { toast(e.message + " Use the physical cutoff."); }
  finally { setTimeout(() => $("stop").classList.remove("pressed"), 300); }
}
$("stop").onclick = stop;
$("reset").onclick = () => act("reset");
document.addEventListener("keydown", e => { if (e.key === "Escape") stop(); });

$("saveHome").onclick = () => {
  if (!state?.home_mm || confirm("Replace home with the current arm position?")) act("home/save");
};
$("returnHome").onclick = () => act("home/return");
$("calibrate").onclick = () => act("calibrate");
$("continue").onclick = () => act("continue");
$("start").onclick = () => {
  const ml = Number($("targetMl").value);
  if (!selected) return;
  if (!(ml > 0 && ml <= 1000)) { toast("Set a target volume between 1 and 1000 mL."); return; }
  act("start", {preset: selected, target_ml: ml});
};

const LABELS = {saving:"Saving", homing:"Return home", idle: "Ready", calibrating: "Calibrating", running: "Running", stopped: "Stopped",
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
  const locked = Boolean(s.locked || s.stopping);
  if (typeof s.sim === "boolean") {
    document.title = s.sim ? "LabAgent · Simulation" : "LabAgent · Real arm";
  }
  $("hardware").hidden = !s.arm_status;
  $("armStatus").textContent = s.arm_status ? "Real arm · " + s.arm_status : "";
  $("lockNote").hidden = $("reset").hidden = !locked;
  $("reset").disabled = busy || s.stopping;
  $("homePosition").textContent = s.home_mm ? "XYZ " + s.home_mm.join(", ") + " mm" : "Not saved";
  $("saveHome").disabled = locked || busy || !s.arm;
  $("returnHome").disabled = locked || busy || !s.home_mm || !s.arm;
  $("homeFeedback").hidden = locked || !["saving","homing","error","done"].includes(s.mode) || !!s.steps.length;
  $("homeFeedback").textContent = s.message;
  $("continue").disabled = locked;
  $("mode").textContent = locked ? "Locked" : LABELS[s.mode] || s.mode;
  $("mode").className = "pill " + (locked ? "stopped" : s.mode);
  $("message").textContent = locked ? "" : s.message;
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
  $("calibrate").disabled = busy || locked;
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
  $("start").disabled = busy || locked || !cal || !s.phone.online || !selected;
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
    $("level" + n).textContent = !l ? "—" : l.ml == null ? "Unclear" : l.ml.toFixed(1) + " mL";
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
    // Side-mounted phone. Keep the original camera coordinates for calibration.
    const sideways = bitmap.height > bitmap.width;
    const w = sideways ? bitmap.height : bitmap.width;
    const h = sideways ? bitmap.width : bitmap.height;
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    const ctx = c.getContext("2d");
    ctx.save();
    if (sideways) ctx.setTransform(0, -1, 1, 0, 0, h);
    ctx.drawImage(bitmap, 0, 0);
    ctx.restore();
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
  if (!v?.online || !v.tags) return;
  const [w, h] = v.size;
  if (Math.max(w, h) !== o.width || Math.min(w, h) !== o.height) return;
  const point = ([x, y]) => h > w ? [y, w - x] : [x, y];
  const rect = o.getBoundingClientRect();
  const ui = rect.width ? Math.max(1, o.width / rect.width) : 1;
  ctx.lineWidth = 2.5 * ui; ctx.font = `600 ${14 * ui}px InterTight, system-ui, sans-serif`;
  const cylinders = v.tags.filter(t => t.name !== "Gripper")
    .sort((a, b) => point(a.corners[0])[0] - point(b.corners[0])[0]);
  const right = cylinders.length === 2 ? cylinders[1] : null;
  for (const [id, l] of Object.entries(v.levels || {})) {
    ctx.strokeStyle = "#ffcb85"; ctx.setLineDash([6 * ui, 4 * ui]); ctx.beginPath();
    l.quad.map(point).forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath(); ctx.stroke(); ctx.setLineDash([]);
    if (l.line) {
      const [[x1, y1], [x2, y2]] = l.line.map(point);
      ctx.strokeStyle = "#7fd4ff"; ctx.lineWidth = 3 * ui;
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke(); ctx.lineWidth = 2.5 * ui;
      const text = l.ml.toFixed(1) + " mL";
      const onRight = right && Math.abs(point(right.corners[0])[0] - x1) <
        Math.abs(point(cylinders[0].corners[0])[0] - x1);
      const tx = onRight ? Math.max(x1, x2) + 10 * ui : Math.min(x1, x2) - ctx.measureText(text).width - 10 * ui;
      ctx.lineWidth = 4 * ui; ctx.strokeStyle = "#000c"; ctx.strokeText(text, tx, y1 + 5 * ui);
      ctx.fillStyle = "#7fd4ff"; ctx.fillText(text, tx, y1 + 5 * ui); ctx.lineWidth = 2.5 * ui;
    }
  }
  for (const t of v.tags) {
    const col = COLORS[t.name] || "#7fd4ff";
    ctx.strokeStyle = col; ctx.beginPath();
    t.corners.map(point).forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath(); ctx.stroke();
    const [anchor, y] = point(t.corners[0]);
    const text = t.name + (t.tilt != null && t.name !== "Gripper" ? ` · ${deg(t.tilt)}` : "");
    const x = right && t === cylinders[0] ? anchor - ctx.measureText(text).width + 10 * ui : anchor;
    ctx.lineWidth = 4 * ui; ctx.strokeStyle = "#000c"; ctx.strokeText(text, x, y - 8 * ui);
    ctx.fillStyle = col; ctx.fillText(text, x, y - 8 * ui); ctx.lineWidth = 2.5 * ui;
  }
}

setInterval(async () => {
  try { render(await api("state")); }
  catch { $("mode").textContent = "Server offline"; $("mode").className = "pill error"; }
}, 400);
setInterval(frame, 120);

// Mini 3D view: the arm's last reported pose and both cylinders, drawn with a tiny canvas renderer
// (flat-shaded polygons, painter's order). Drag to turn it. Display only: nothing here moves the arm.
const view3d = {az: -0.95, el: 0.42, drag: null};
{
  const c = $("mini");
  c.addEventListener("pointerdown", e => { view3d.drag = [e.clientX, e.clientY]; c.setPointerCapture(e.pointerId); });
  c.addEventListener("pointermove", e => {
    if (!view3d.drag) return;
    view3d.az -= (e.clientX - view3d.drag[0]) * 0.012;
    view3d.el = Math.max(0.05, Math.min(1.3, view3d.el + (e.clientY - view3d.drag[1]) * 0.012));
    view3d.drag = [e.clientX, e.clientY];
    if (state) mini(state);
  });
  c.addEventListener("pointerup", () => view3d.drag = null);
}
const V = {
  add: (a, b) => a.map((v, i) => v + b[i]), sub: (a, b) => a.map((v, i) => v - b[i]),
  mul: (a, k) => a.map(v => v * k), dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  norm: a => { const n = Math.hypot(...a) || 1; return a.map(v => v / n); },
};
// A box from p to q with a square section w, its sides turned by `roll` about the p->q axis.
function box(p, q, w, color, roll = 0, up = [0, 0, 1]) {
  const ax = V.norm(V.sub(q, p));
  let u = V.cross(ax, up); if (Math.hypot(...u) < 1e-6) u = V.cross(ax, [1, 0, 0]);
  u = V.norm(u); let v = V.cross(ax, u);
  [u, v] = [V.add(V.mul(u, Math.cos(roll)), V.mul(v, Math.sin(roll))), V.sub(V.mul(v, Math.cos(roll)), V.mul(u, Math.sin(roll)))];
  const c = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([a, b]) => V.add(V.mul(u, a * w / 2), V.mul(v, b * w / 2)));
  const P = c.map(o => V.add(p, o)), Q = c.map(o => V.add(q, o));
  const faces = [[P[0], P[1], P[2], P[3]], [Q[3], Q[2], Q[1], Q[0]]];
  for (let i = 0; i < 4; i++) faces.push([P[i], P[(i + 1) % 4], Q[(i + 1) % 4], Q[i]]);
  return faces.map(f => ({pts: f, color}));
}
// An upright (or tilted) cylinder: n-sided prism from base b along axis ax, height h, radius r.
function tube(b, ax, h, r, color, n = 12) {
  ax = V.norm(ax);
  let u = V.cross(ax, [1, 0, 0]); if (Math.hypot(...u) < 1e-6) u = V.cross(ax, [0, 1, 0]);
  u = V.norm(u); const v = V.cross(ax, u), top = V.add(b, V.mul(ax, h));
  const ring = o => Array.from({length: n}, (_, i) => {
    const a = i / n * 2 * Math.PI;
    return V.add(o, V.add(V.mul(u, r * Math.cos(a)), V.mul(v, r * Math.sin(a))));
  });
  const B = ring(b), T = ring(top), faces = [{pts: T.slice().reverse(), color}];
  for (let i = 0; i < n; i++) faces.push({pts: [B[i], B[(i + 1) % n], T[(i + 1) % n], T[i]], color});
  return faces;
}
function mini(s) {
  const c = $("mini"), ctx = c.getContext("2d"), W = c.width, H = c.height;
  ctx.clearRect(0, 0, W, H);
  const target = [0.18, 0, 0.1], dist = 0.85;
  const eye = V.add(target, [dist * Math.cos(view3d.el) * Math.cos(view3d.az),
    dist * Math.cos(view3d.el) * Math.sin(view3d.az), dist * Math.sin(view3d.el)]);
  const fwd = V.norm(V.sub(target, eye)), right = V.norm(V.cross(fwd, [0, 0, 1])), up = V.cross(right, fwd);
  const f = H * 2.1;
  const project = p => {
    const d = V.sub(p, eye), z = V.dot(d, fwd);
    return [W / 2 + f * V.dot(d, right) / z, H / 2 - f * V.dot(d, up) / z, z];
  };
  const light = V.norm([0.4, -0.5, 0.8]);
  const faces = [];
  // Bench grid
  ctx.strokeStyle = "#232323"; ctx.lineWidth = 1;
  for (let k = -0.1; k <= 0.451; k += 0.05) {
    for (const [a, b] of [[[k, -0.25, 0], [k, 0.25, 0]], [[-0.1, k - 0.15, 0], [0.45, k - 0.15, 0]]]) {
      const [x1, y1] = project(a), [x2, y2] = project(b);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    }
  }
  // Cylinders, at their grasp points; the held one tilts with the wrist.
  const levels = s.view?.levels || {};
  const arm = s.arm;
  for (const [id, mmv] of Object.entries(s.view?.cylinders_mm || {})) {
    const g = mmv.map(v => v / 1000);
    const held = s.held != null && String(s.held) === id && arm;
    const roll = held ? arm.roll_deg * Math.PI / 180 : 0;
    const out = V.norm([g[0], g[1], 0]);
    const ax = [Math.sin(roll) * out[1] * -1 + 0, Math.sin(roll) * out[0], Math.cos(roll)];
    const base = V.sub(g, V.mul(ax, 0.09));
    faces.push(...tube(base, ax, 0.17, 0.016, [127, 212, 255, 0.35]));
    const ml = levels[id]?.ml;
    if (ml) faces.push(...tube(V.add(base, V.mul(ax, 0.01)), ax, 0.15 * Math.min(1, ml / 50), 0.013, [60, 130, 210, 0.9]));
  }
  if (arm) {
    const t = arm.tcp_mm.map(v => v / 1000), sh = [0, 0, 0.11];
    const L1 = 0.12, L2 = 0.2, h = Math.hypot(t[0], t[1]), az = Math.atan2(t[1], t[0]);
    const dz = t[2] - sh[2], d = Math.min(Math.hypot(h, dz), L1 + L2 - 1e-6);
    const a = Math.atan2(dz, h) + Math.acos(Math.max(-1, Math.min(1, (L1 * L1 + d * d - L2 * L2) / (2 * L1 * d))));
    const el = [Math.cos(az) * L1 * Math.cos(a), Math.sin(az) * L1 * Math.cos(a), sh[2] + L1 * Math.sin(a)];
    faces.push(...tube([0, 0, 0], [0, 0, 1], 0.05, 0.045, [70, 70, 74, 1]));
    faces.push(...box([0, 0, 0.04], sh, 0.04, [234, 234, 231, 1]));
    faces.push(...box(sh, el, 0.032, [234, 234, 231, 1]));
    const out = V.norm([Math.cos(az), Math.sin(az), 0]);
    const wrist = V.sub(t, V.mul(out, 0.05));
    faces.push(...box(el, wrist, 0.028, [234, 234, 231, 1]));
    // Jaws, turned by the wrist roll, apart by the gripper opening.
    const roll = arm.roll_deg * Math.PI / 180, o = 0.008 + 0.022 * arm.opening;
    const side = V.norm(V.cross(out, [0, 0, 1]));
    const sideR = V.add(V.mul(side, Math.cos(roll)), V.mul([0, 0, 1], Math.sin(roll)));
    for (const k of [-1, 1]) {
      const off = V.mul(sideR, k * o);
      faces.push(...box(V.add(wrist, off), V.add(V.add(t, V.mul(out, 0.02)), off), 0.01, [210, 248, 165, 1], roll));
    }
  }
  // Painter's order, flat shading
  const drawn = faces.map(fc => {
    const pr = fc.pts.map(project);
    const n = V.norm(V.cross(V.sub(fc.pts[1], fc.pts[0]), V.sub(fc.pts[2], fc.pts[0])));
    return {pr, n, color: fc.color, z: pr.reduce((m, p) => m + p[2], 0) / pr.length};
  }).filter(d => d.pr.every(p => p[2] > 0.05)).sort((a, b) => b.z - a.z);
  for (const d of drawn) {
    const lit = 0.45 + 0.55 * Math.abs(V.dot(d.n, light));
    const [r, g, b, al] = d.color;
    ctx.fillStyle = `rgba(${r * lit | 0},${g * lit | 0},${b * lit | 0},${al})`;
    ctx.beginPath(); d.pr.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)); ctx.closePath(); ctx.fill();
  }
  if (!arm) {
    ctx.fillStyle = "#a2a2a0"; ctx.font = "500 16px GeistMono, monospace";
    ctx.fillText("no arm reading yet", 14, H - 14);
  }
}
