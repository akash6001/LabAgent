// RUA web UI: polls /api/state, shows MJPEG streams, draws the beaker box, sends actions.
const $ = (id) => document.getElementById(id);
let S = null;              // latest state
let camName = null;        // which camera stream is shown
let drawing = false;

const post = (url, body = {}) =>
  fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then(async (r) => { const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status); return j; });
const fmt = (v, d = 1) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const esc = (s) => String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));

const HINTS = {
  1: "Use LabAgent for pickup. Log every try with ✓ / ✗.",
  2: "Pick up and pour into the target container. Log every try.",
  3: "Side view of the beaker: draw the beaker box, then press Initial level before pouring and Final level after. Type the true ml to track accuracy.",
  4: "Tape a black-and-white VERTICALLY striped card behind the beaker (mode switches to stripes). Measure again and compare the accuracy with plain mode.",
};

// ---------------------------------------------------------------- streams
let scene = null;
let sceneMode = "";
let sceneLoading = false;
let sceneTimer = null;
let sceneExpiry = null;

function updateScene(data) {
  clearTimeout(sceneExpiry);
  const age = data?.age_ms;
  const live = data?.online === true && Number.isFinite(age) && age >= 0 && age < 750 &&
    typeof data.arm === "string" && data.arm && Array.isArray(data.jointNames) && data.jointNames.length === 5 &&
    Array.isArray(data.measuredJoints) && data.measuredJoints.length === 5 &&
    data.measuredJoints.every(Number.isFinite) && Number.isFinite(data.gripperOpening);
  sceneMode = live ? data.mode || "online" : "";
  const label = live ? data.arm + " · " + sceneMode : "Waiting for feedback";
  if ($("sceneStatus").textContent !== label) $("sceneStatus").textContent = label;
  $("sceneStatus").classList.toggle("live", live);
  scene.update(live ? data : null);
  if (live) sceneExpiry = setTimeout(() => updateScene(null), 750 - age);
}

async function pollScene() {
  const started = performance.now();
  const current = scene;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 1000);
  let data = null;
  try {
    const response = await fetch("/api/scene", { cache: "no-store", signal: controller.signal });
    if (response.ok) data = await response.json();
  } catch {
    // Never leave the previous pose on screen when live telemetry disappears.
  } finally {
    clearTimeout(timeout);
  }
  if (!current || scene !== current) return;
  if (Number.isFinite(data?.age_ms)) data.age_ms += performance.now() - started;
  updateScene(data);
  sceneTimer = setTimeout(pollScene, sceneMode ? 200 : 1000);
}

async function startScene() {
  if (scene || sceneLoading) return;
  sceneLoading = true;
  try {
    const { mount } = await import("/scene-assets/scene.js");
    scene = mount($("sceneHost"));
    pollScene();
  } catch {
    $("sceneStatus").textContent = "Viewer unavailable";
    $("sceneHost").textContent = "Build the RUA scene on the LabAgent computer and reload this page.";
  }
}

window.addEventListener("pagehide", () => {
  clearTimeout(sceneTimer);
  clearTimeout(sceneExpiry);
  scene?.destroy();
  scene = null;
  sceneLoading = false;
});
window.addEventListener("pageshow", (e) => {
  if (e.persisted && S?.live_scene) startScene();
});

function setCam(name) {
  if (camName === name) return;
  camName = name;
  $("camImg").src = `/stream/${name}.mjpg`;
}

// ---------------------------------------------------------------- render state
function chip(text, cls) { return `<span class="chip ${cls}">${esc(text)}</span>`; }

function render(s) {
  S = s;
  document.querySelector("footer").hidden = s.live_scene && !s.agent.running;
  $("labLink").hidden = !s.live_scene || !["127.0.0.1", "localhost"].includes(location.hostname);
  const cams = Object.keys(s.cams);
  if (!camName) setCam(s.level_cam);
  $("camTabs").innerHTML = cams.length > 1
    ? cams.map((c) => `<button class="${c === camName ? "active" : ""}" data-cam="${c}">${c === "main" ? "scene" : "beaker"}</button>`).join("")
    : "";
  const cam = s.cams[camName] || s.cams.main;
  if (cam.browser && cam.status !== "ok") {
    showPh("camPh", true, "Waiting for the phone camera",
      `On the phone (same Wi-Fi) open ${s.send_url} , accept the certificate warning and press Start.`);
  } else {
    showPh("camPh", cam.status !== "ok", cam.status === "starting" ? "Starting camera…" : "No camera",
      cam.message + " · retrying every few seconds. Other camera: --cam N (python3 rua_web/server.py --list-cams), phone: --phone.");
  }
  $("camLabel").textContent = cam.label + (cam.size ? ` · ${cam.size.join("×")}` : "");
  $("scenePane").hidden = !s.live_scene;
  $("simPane").hidden = s.live_scene;
  if (s.live_scene) {
    startScene();
  } else {
    if (!$("simImg").hasAttribute("src")) $("simImg").src = "/stream/sim.mjpg";
    showPh("simPh", s.sim.status !== "ok", s.sim.status === "starting" ? "Starting MuJoCo…" : "Simulation not running", s.sim.message);
    $("simInfo").textContent = s.sim.status === "ok"
      ? (s.sim.mirroring ? "mirroring the real arm" : "not mirroring the arm") : "";
  }

  // chips
  $("chips").innerHTML = [
    chip(`${cam.label} ${cam.status === "ok" ? cam.fps + " fps" : cam.status === "waiting" ? "waiting" : "off"}`,
      cam.status === "ok" ? "ok" : cam.status === "waiting" ? "warn" : "err"),
    s.live_scene ? "" : chip("sim " + s.sim.status, s.sim.status === "ok" ? "ok" : "warn"),
    s.live_scene ? "" : chip(s.agent.connected ? "Agent connected" : "Agent offline", s.agent.connected ? "ok" : "warn"),
  ].join("");

  // overlays + mode
  document.querySelectorAll("[data-ov]").forEach((el) => { el.checked = s.settings.overlays[el.dataset.ov]; });
  document.querySelectorAll("[data-mode]").forEach((b) => b.classList.toggle("active", b.dataset.mode === s.settings.level.mode));

  // level + tilt
  const L = s.level;
  const mlEl = $("mlVal").parentElement;
  if (L && L.ml_smooth !== null) {
    $("mlVal").textContent = fmt(L.ml_smooth);
    mlEl.className = "big" + (L.ok ? "" : " warn");
    $("mlNote").textContent = L.note || `contrast ${fmt(L.contrast)} · ${s.settings.level.mode}`;
  } else {
    $("mlVal").textContent = "–"; mlEl.className = "big stale";
    $("mlNote").textContent = L ? L.note : "camera not ready";
  }
  const tilt = L ? L.tilt_deg : null;
  const t1 = tilt === null || tilt === undefined ? null : Math.abs(tilt) < 0.05 ? 0 : tilt;
  $("tiltVal").textContent = t1 === null ? "–" : (t1 >= 0 ? "+" : "") + fmt(t1);
  $("tiltVal").parentElement.className = "big" + (tilt === null || tilt === undefined ? " stale" : Math.abs(tilt) > s.settings.level.max_tilt_deg ? " warn" : "");
  $("tiltNote").textContent = s.settings.level.beaker_tag_id === null ? "set a beaker tag id (settings) to measure tilt"
    : tilt === null || tilt === undefined ? `tag ${s.settings.level.beaker_tag_id} not visible` : `from tag ${s.settings.level.beaker_tag_id}`;

  // stages
  $("stageRule").textContent = `consistent = ${s.consistent_n} successes in a row`;
  $("stageBtns").innerHTML = s.stages.map((st) =>
    `<button data-stage="${st.stage}" class="${st.stage === s.stage ? "active" : ""} ${st.consistent ? "done" : ""}">
      <span class="n">${st.stage}</span> ${esc(st.name)}<span class="c">${st.ok}/${st.n} ok · streak ${st.streak}${st.consistent ? " ✓" : ""}</span></button>`).join("");
  const cur = s.stages[s.stage - 1];
  let hint = HINTS[s.stage];
  if (cur.consistent && s.stage < 4) hint += ` <span class="next">Consistent: move on to stage ${s.stage + 1}.</span>`;
  if (s.stage === 3 && s.accuracy.plain && s.accuracy.plain.mean_abs > 2) hint += ` <span class="next">Plain-mode error ${s.accuracy.plain.mean_abs} ml: try stage 4.</span>`;
  $("stageHint").innerHTML = hint;
  $("dots").innerHTML = cur.recent.map((ok) => `<i class="${ok ? "y" : "n"}"></i>`).join("");
  $("measureBox").style.display = s.stage >= 3 ? "" : "none";
  $("iniVal").textContent = s.last.initial ? fmt(s.last.initial.ml) : "–";
  $("finVal").textContent = s.last.final ? fmt(s.last.final.ml) : "–";
  $("pourVal").textContent = s.poured === null ? "–" : fmt(s.poured) + " ml";
  const acc = Object.entries(s.accuracy);
  $("accBox").innerHTML = acc.length ? "accuracy vs true ml: " + acc.map(([m, a]) => `<b>${m}</b> ±${a.mean_abs} ml avg, ${a.max_abs} max (n=${a.n})`).join(" · ") : "";
  $("promptStage").textContent = `stage ${s.stage}`;

  // settings inputs (don't overwrite while typing)
  const lv = s.settings.level;
  for (const [id, key] of [["mlTop", "ml_top"], ["mlBottom", "ml_bottom"], ["beakerTag", "beaker_tag_id"], ["minContrast", "min_contrast"]]) {
    if (document.activeElement !== $(id)) $(id).value = lv[key] === null ? "" : lv[key];
  }

  // system status
  const sdkLines = [
    ["joints", s.live_scene ? sceneMode || "Waiting for feedback" : s.sim.mirroring ? "ok" : s.sim.joint_msg || "–"],
    ["agent", s.live_scene ? "Use the LabAgent console on the laptop" : s.agent.connected ? "Connected" : "Offline"],
  ];
  $("sysList").innerHTML =
    Object.entries(s.cams).map(([k, c]) => `<div><b>camera ${k}</b>${esc(c.status)} ${c.size ? c.size.join("×") : ""} ${esc(c.message)}</div>`).join("") +
    (s.live_scene ? "" : `<div><b>simulation</b>${esc(s.sim.status)} ${esc(s.sim.message)}</div>`) +
    sdkLines.map(([k, v]) => `<div><b>SDK ${k}</b>${esc(v)}</div>`).join("") +
    (s.stop_msg ? `<div><b>stop</b>${esc(s.stop_msg)}</div>` : "");

  // agent log
  const log = s.agent.log;
  $("log").innerHTML = log.map((l) => `<div><span class="t">${l.t}</span>${esc(l.text)}</div>`).join("");
  $("logLast").textContent = log.length ? `agent: ${log[log.length - 1].text}` : "agent log";
  $("sendBtn").disabled = s.agent.running;
  $("sendBtn").textContent = s.agent.running ? "running…" : "Send";
}

function showPh(id, show, title, msg) {
  const el = $(id);
  el.classList.toggle("show", show);
  el.querySelector("b").textContent = title;
  el.querySelector("span").textContent = msg || "";
}

let failing = 0;
async function poll() {
  try {
    const r = await fetch("/api/state");
    render(await r.json());
    failing = 0;
  } catch (e) {
    if (++failing === 3) $("chips").innerHTML = chip("server not reachable: is server.py running?", "err");
  }
  setTimeout(poll, 500);
}
poll();

// ---------------------------------------------------------------- controls
document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.cam) setCam(b.dataset.cam);
  if (b.dataset.stage) post("/api/stage", { stage: +b.dataset.stage });
  if (b.dataset.mode) post("/api/settings", { mode: b.dataset.mode });
});
document.querySelectorAll("[data-ov]").forEach((el) =>
  el.addEventListener("change", () => post("/api/settings", { overlays: { [el.dataset.ov]: el.checked } })));
for (const [id, key] of [["mlTop", "ml_top"], ["mlBottom", "ml_bottom"], ["beakerTag", "beaker_tag_id"], ["minContrast", "min_contrast"]]) {
  $(id).addEventListener("change", () => post("/api/settings", { [key]: $(id).value }).catch((e) => alert(e.message)));
}
$("okBtn").onclick = () => post("/api/trial", { ok: true });
$("failBtn").onclick = () => post("/api/trial", { ok: false });
$("undoBtn").onclick = () => post("/api/trial/undo");
async function measure(kind, btn) {
  btn.disabled = true; const t = btn.textContent; btn.textContent = "measuring…";
  try {
    const r = await post("/api/measure", { kind, actual_ml: $("actualMl").value });
    if (r.ml === null) alert(`No level found: ${r.note || "check the beaker box"}`);
    else if (r.note) alert(`${kind} = ${r.ml} ml, but: ${r.note}`);
    $("actualMl").value = "";
  } catch (e) { alert(e.message); }
  btn.disabled = false; btn.textContent = t;
}
$("initBtn").onclick = (e) => measure("initial", e.target);
$("finalBtn").onclick = (e) => measure("final", e.target);
$("stopBtn").onclick = async () => {
  const r = await post("/api/stop");
  if (r.message.includes("NOT")) alert(r.message);
};
$("promptForm").onsubmit = async (e) => {
  e.preventDefault();
  const p = $("prompt").value.trim();
  if (!p) return;
  try { await post("/api/agent", { prompt: p }); $("prompt").value = ""; $("logBox").open = true; } catch (err) { alert(err.message); }
};

// ---------------------------------------------------------------- sim orbit
(() => {
  const v = $("simView");
  let last = null;
  v.addEventListener("pointerdown", (e) => { last = [e.clientX, e.clientY]; v.setPointerCapture(e.pointerId); });
  v.addEventListener("pointermove", (e) => {
    if (!last) return;
    const dx = e.clientX - last[0], dy = e.clientY - last[1];
    if (Math.abs(dx) + Math.abs(dy) < 3) return;
    last = [e.clientX, e.clientY];
    post("/api/sim/view", { dx, dy });
  });
  v.addEventListener("pointerup", () => { last = null; });
  v.addEventListener("wheel", (e) => { e.preventDefault(); post("/api/sim/view", { zoom: e.deltaY }); }, { passive: false });
  v.addEventListener("dblclick", () => post("/api/sim/view", { reset: true }));
})();

// ---------------------------------------------------------------- beaker box drawing
(() => {
  const img = $("camImg"), cv = $("roiCanvas");
  let start = null, cur = null;
  // displayed image rectangle inside the element (object-fit: contain)
  function imgRect() {
    const r = cv.getBoundingClientRect();
    const iw = img.naturalWidth || 16, ih = img.naturalHeight || 9;
    const s = Math.min(r.width / iw, r.height / ih);
    const w = iw * s, h = ih * s;
    return { x: r.left + (r.width - w) / 2, y: r.top + (r.height - h) / 2, w, h, r };
  }
  function norm(e) {
    const R = imgRect();
    return [Math.min(1, Math.max(0, (e.clientX - R.x) / R.w)), Math.min(1, Math.max(0, (e.clientY - R.y) / R.h))];
  }
  function paint() {
    const R = imgRect(), ctx = cv.getContext("2d");
    cv.width = R.r.width * devicePixelRatio; cv.height = R.r.height * devicePixelRatio;
    ctx.scale(devicePixelRatio, devicePixelRatio);
    ctx.clearRect(0, 0, R.r.width, R.r.height);
    if (!drawing) return;
    ctx.fillStyle = "rgba(0,0,0,.35)"; ctx.fillRect(0, 0, R.r.width, R.r.height);
    ctx.fillStyle = "#fff"; ctx.font = "13px system-ui";
    ctx.fillText("Drag over the inside of the beaker: bottom = inner bottom, top = the ml_top mark. Esc cancels.", 10, 20);
    if (start && cur) {
      const ox = R.x - R.r.left, oy = R.y - R.r.top;
      const x = ox + Math.min(start[0], cur[0]) * R.w, y = oy + Math.min(start[1], cur[1]) * R.h;
      const w = Math.abs(cur[0] - start[0]) * R.w, h = Math.abs(cur[1] - start[1]) * R.h;
      ctx.clearRect(x, y, w, h);
      ctx.strokeStyle = "#ffdc00"; ctx.lineWidth = 2; ctx.strokeRect(x, y, w, h);
    }
  }
  function setDrawing(on) {
    drawing = on; start = cur = null;
    cv.classList.toggle("drawing", on);
    $("drawBtn").classList.toggle("active", on);
    if (on && camName !== S.level_cam) setCam(S.level_cam);
    paint();
  }
  $("drawBtn").onclick = () => setDrawing(!drawing);
  $("clearBtn").onclick = () => post("/api/roi/clear");
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && drawing) setDrawing(false); });
  cv.addEventListener("pointerdown", (e) => { start = cur = norm(e); cv.setPointerCapture(e.pointerId); paint(); });
  cv.addEventListener("pointermove", (e) => { if (start) { cur = norm(e); paint(); } });
  cv.addEventListener("pointerup", async (e) => {
    if (!start) return;
    cur = norm(e);
    const [x0, x1] = [Math.min(start[0], cur[0]), Math.max(start[0], cur[0])];
    const [y0, y1] = [Math.min(start[1], cur[1]), Math.max(start[1], cur[1])];
    setDrawing(false);
    if (x1 - x0 < 0.01 || y1 - y0 < 0.03) return;
    try {
      const r = await post("/api/roi", { quad_norm: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]] });
      $("tiltNote").textContent = r.tied_to_tag ? "box follows the beaker tag" : "box fixed in the image (no beaker tag seen)";
    } catch (err) { alert(err.message); }
  });
  window.addEventListener("resize", paint);
})();
