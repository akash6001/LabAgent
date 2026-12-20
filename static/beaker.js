// Beaker level and tilt from the phone camera. Read-only: no request here moves the arm.
// Keeps clear of bench.js: no global key handlers, so Esc always reaches Stop.
const $ = id => document.getElementById(id);
const phone = $("phoneVideo"), overlay = $("beakerOverlay");
let data = null, drawing = false, drag = null, busy = false, polling = false;

async function api(body) {
  const r = await fetch("/api/beaker", {
    method: body ? "POST" : "GET",
    headers: {"X-LabAgent": "1", "Content-Type": "application/json"},
    body: body && JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(body ? 8000 : 2400),
  });
  const reply = await r.json();
  if (!r.ok) throw Error(typeof reply.detail === "string" ? reply.detail : "Check the beaker values.");
  return reply;
}
let toastTimer;
function toast(message) {
  clearTimeout(toastTimer);
  $("toast").textContent = message; $("toast").hidden = false;
  toastTimer = setTimeout(() => $("toast").hidden = true, 6200);
}
const fmt = (v, unit, digits=1) => v == null ? "—" : (Math.abs(v) < 0.05 ? 0 : v).toFixed(digits) + unit;
const signed = v => v == null ? "—" : (v >= 0.05 ? "+" : "") + (Math.abs(v) < 0.05 ? "0.0" : v.toFixed(1)) + "°";

// Image pixels <-> overlay CSS pixels (both canvases use object-fit: contain).
function fit() {
  const r = overlay.getBoundingClientRect(), w = overlay.width, h = overlay.height;
  const s = Math.min(r.width / w, r.height / h);
  return {r, s, x: (r.width - w * s) / 2, y: (r.height - h * s) / 2};
}
function toImage(e) {
  const f = fit();
  return [
    Math.max(0, Math.min(overlay.width - 1, (e.clientX - f.r.left - f.x) / f.s)),
    Math.max(0, Math.min(overlay.height - 1, (e.clientY - f.r.top - f.y) / f.s)),
  ];
}

function label(ctx, text, x, y, colour, ui) {
  ctx.font = `600 ${Math.round(15 * ui)}px system-ui,sans-serif`;
  ctx.lineWidth = 4 * ui; ctx.strokeStyle = "#000c"; ctx.strokeText(text, x, y);
  ctx.fillStyle = colour; ctx.fillText(text, x, y);
}
function poly(ctx, pts, colour, width) {
  ctx.beginPath(); pts.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
  ctx.closePath(); ctx.strokeStyle = colour; ctx.lineWidth = width; ctx.stroke();
}
function paint() {
  overlay.hidden = phone.hidden;
  if (phone.hidden) return;
  if (overlay.width !== phone.width || overlay.height !== phone.height) {
    overlay.width = phone.width; overlay.height = phone.height;
  }
  // Line widths and text in screen pixels, whatever the phone resolution.
  const ctx = overlay.getContext("2d"), ui = overlay.clientWidth ? 1 / fit().s : 1;
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  const live = data?.online && data.size?.[0] === overlay.width && data.size?.[1] === overlay.height;
  if (live) {
    for (const [id, q] of Object.entries(data.tags)) {
      poly(ctx, q, "#3dd4ac", 2 * ui);
      label(ctx, "ID " + id, q[0][0], q[0][1] - 6 * ui, "#3dd4ac", ui);
    }
    const r = data.reading;
    if (r?.quad && !drag) {
      poly(ctx, r.quad, "#ffd23f", 2 * ui);
      if (r.line) {
        const [[ax, ay], [bx, by]] = r.line, colour = r.ok ? "#33e1ff" : "#ff9a3c";
        ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by);
        ctx.strokeStyle = colour; ctx.lineWidth = 3 * ui; ctx.stroke();
        label(ctx, fmt(r.ml_smooth, " mL"), Math.max(ax, bx) + 6 * ui, (ay + by) / 2 + 5 * ui, colour, ui);
      }
      if (r.tilt_deg != null) {
        const x = Math.min(...r.quad.map(p => p[0])), y = Math.max(...r.quad.map(p => p[1]));
        label(ctx, "tilt " + signed(r.tilt_deg), x, Math.min(overlay.height - 4 * ui, y + 20 * ui), "#ff8cff", ui);
      }
    }
  }
  if (drag) {
    const [[x0, y0], [x1, y1]] = [drag.a, drag.b];
    poly(ctx, [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], "#ffd23f", 2 * ui);
  }
}

function stages(d) {
  $("beakerStages").replaceChildren(...d.stages.map(st => {
    const li = document.createElement("li");
    li.classList.toggle("current", st.stage === d.stage);
    const name = document.createElement("span");
    name.textContent = st.stage + ". " + st.name;
    const runs = document.createElement("span"); runs.className = "runs";
    runs.title = `${st.ok} of ${st.n} worked · ${st.streak} in a row`;
    runs.append(...st.recent.map(ok => { const i = document.createElement("i"); i.className = ok ? "ok" : "bad"; return i; }));
    const count = document.createElement("small");
    count.textContent = st.consistent ? "" : `${st.streak}/${d.consistent_n} in a row`;
    li.append(name, runs, count);
    if (st.consistent) {
      const done = document.createElement("span"); done.className = "done"; done.textContent = "Consistent ✓";
      li.append(done);
    }
    if (st.stage !== d.stage) {
      const go = document.createElement("button"); go.type = "button"; go.textContent = "Work on this";
      go.onclick = () => act({action: "settings", stage: st.stage});
      li.append(go);
    }
    return li;
  }));
}

function render(d) {
  data = d;
  const r = d.reading;
  $("beakerState").textContent = d.online ? "Live" : "Waiting";
  $("beakerState").classList.toggle("on", d.online);
  $("beakerLevel").textContent = r?.ok ? fmt(r.ml_smooth, " mL") : "—";
  $("beakerTilt").textContent = signed(r?.tilt_deg);
  $("beakerInitial").textContent = fmt(d.last.initial?.ml, " mL");
  $("beakerFinal").textContent = fmt(d.last.final?.ml, " mL");
  $("beakerPoured").textContent = fmt(d.poured, " mL");
  const note = !d.online ? "Waiting for a fresh phone frame. Start the phone bridge." :
    drawing ? "Drag over the inside of the beaker on the phone view." :
    d.issue || r?.note || (d.settings.mode === "stripes" ? "Striped background mode." : "");
  $("beakerNote").textContent = note;
  $("beakerNote").classList.toggle("warn", !!(d.online && (d.issue || (r && !r.ok && r.quad))));
  $("beakerBox").disabled = !d.online;
  $("beakerMeasureInitial").disabled = $("beakerMeasureFinal").disabled = busy || !d.online || !r?.ok;
  if (!$("beakerSettings").contains(document.activeElement)) {
    $("beakerMode").value = d.settings.mode;
    $("beakerBottom").value = d.settings.ml_bottom;
    $("beakerTop").value = d.settings.ml_top;
    $("beakerTag").value = d.settings.beaker_tag_id ?? "";
  }
  stages(d);
  if (!d.online && drawing) setDrawing(false);
  paint();
}

async function act(body) {
  try { render(await api(body)); }
  catch (e) { toast(e.message); }
}
async function poll() {
  if (polling || document.hidden || $("bench").hidden) return;
  polling = true;
  try { render(await api()); }
  catch { data = null; $("beakerState").textContent = "Offline"; $("beakerState").classList.remove("on"); paint(); }
  finally { polling = false; }
}
setInterval(poll, 400);
document.addEventListener("visibilitychange", poll);
// Keep the overlay hidden with the phone image between polls.
new MutationObserver(paint).observe(phone, {attributes: true, attributeFilter: ["hidden", "width", "height"]});

function setDrawing(on) {
  drawing = on; drag = null;
  overlay.classList.toggle("drawing", on);
  $("beakerBox").setAttribute("aria-pressed", String(on));
  paint();
}
$("beakerBox").onclick = () => {
  setDrawing(!drawing);
  if (drawing) $("phoneFeed").scrollIntoView({block: "nearest"});
};
overlay.addEventListener("pointerdown", e => {
  if (!drawing) return;
  overlay.setPointerCapture(e.pointerId);
  const p = toImage(e); drag = {a: p, b: p}; paint();
});
overlay.addEventListener("pointermove", e => {
  if (drag) { drag.b = toImage(e); paint(); }
});
overlay.addEventListener("pointerup", async () => {
  if (!drag) return;
  const [[ax, ay], [bx, by]] = [drag.a, drag.b];
  const x0 = Math.min(ax, bx), x1 = Math.max(ax, bx), y0 = Math.min(ay, by), y1 = Math.max(ay, by);
  const size = [overlay.width, overlay.height];
  setDrawing(false);
  await act({action: "box", quad: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], size});
});
overlay.addEventListener("pointercancel", () => { drag = null; paint(); });

async function measure(kind) {
  busy = true;
  $("beakerMeasureInitial").disabled = $("beakerMeasureFinal").disabled = true;
  $("beakerNote").textContent = "Measuring for 1.5 s. Keep the beaker still…";
  try {
    const d = await api({action: kind});
    const row = d.last[kind];
    toast(row?.ml != null ? `${kind[0].toUpperCase() + kind.slice(1)} level ${row.ml.toFixed(1)} mL saved to the notebook.`
      : "No level measured. " + (row?.note || ""));
    busy = false; render(d);
  } catch (e) { toast(e.message); }
  finally { busy = false; }
}
$("beakerMeasureInitial").onclick = () => measure("initial");
$("beakerMeasureFinal").onclick = () => measure("final");
$("beakerPass").onclick = () => act({action: "trial", ok: true});
$("beakerFail").onclick = () => act({action: "trial", ok: false});
$("beakerForm").onsubmit = e => {
  e.preventDefault();
  const tag = $("beakerTag").value;
  act({action: "settings", mode: $("beakerMode").value, ml_bottom: Number($("beakerBottom").value),
    ml_top: Number($("beakerTop").value), beaker_tag_id: tag === "" ? null : Number(tag)});
};
poll();
