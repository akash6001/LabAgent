// Streams this device's camera to the RUA server as JPEG frames (POST /api/frame).
const $ = (id) => document.getElementById(id);
const video = $("v"), canvas = document.createElement("canvas");
let stream = null, running = false, sent = 0, tCount = performance.now(), wake = null;

function status(text, cls = "") { $("status").textContent = text; $("status").className = cls; }

if (!window.isSecureContext || !navigator.mediaDevices) {
  status("This browser only allows the camera over HTTPS. Restart the server with --phone (or --https) and open the https:// address.", "err");
  $("start").disabled = true;
}

async function listDevices() {
  try {
    const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
    const keep = $("dev").value;
    $("dev").innerHTML = `<option value="">back camera</option>` +
      devs.map((d, i) => `<option value="${d.deviceId}">${d.label || "camera " + (i + 1)}</option>`).join("");
    $("dev").value = keep;
  } catch (e) { /* labels need permission first */ }
}

async function openCamera() {
  const [w, h] = $("res").value.split("x").map(Number);
  const video_c = { width: { ideal: w }, height: { ideal: h } };
  if ($("dev").value) video_c.deviceId = { exact: $("dev").value };
  else video_c.facingMode = { ideal: "environment" };
  if (stream) stream.getTracks().forEach((t) => t.stop());
  stream = await navigator.mediaDevices.getUserMedia({ video: video_c, audio: false });
  video.srcObject = stream;
  await video.play();
  listDevices();
}

let generation = 0, upload = null;

async function loop(session) {
  while (running && session === generation) {
    const t0 = performance.now();
    if (video.videoWidth) {
      if (canvas.width !== video.videoWidth || canvas.height !== video.videoHeight) {
        canvas.width = video.videoWidth; canvas.height = video.videoHeight;
      }
      canvas.getContext("2d").drawImage(video, 0, 0);
      const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", 0.8));
      if (!running || session !== generation) return;
      const controller = new AbortController();
      upload = controller;
      // Never queue old camera images behind a stalled request.
      const timer = setTimeout(() => controller.abort(), 1200);
      try {
        if (!blob) throw Error("Camera did not supply an image");
        const r = await fetch("/api/frame", { signal: controller.signal, method: "POST", body: blob, headers: { "Content-Type": "image/jpeg" } });
        if (r.status === 403) { status("Access key missing: open the full address printed by the server (…/send?key=…).", "err"); stop(); return; }
        if (!r.ok) throw new Error("server " + r.status);
        const j = await r.json();
        sent++;
        const now = performance.now();
        if (now - tCount > 1000) {
          const fps = (sent * 1000) / (now - tCount);
          sent = 0; tCount = now;
          status(`streaming ${video.videoWidth}×${video.videoHeight} at ${fps.toFixed(1)} fps` +
            (j.streams.length ? "" : "  (the server isn't using the browser camera: start it with --phone)"), j.streams.length ? "ok" : "err");
        }
      } catch (e) {
        if (!running || session !== generation) return;
        const reason = controller.signal.aborted ? "Upload timed out" : e.message;
        status(reason + ". Retrying with a fresh frame…", "err");
        await new Promise((r) => setTimeout(r, 150));
      } finally {
        clearTimeout(timer);
        if (upload === controller) upload = null;
      }
    }
    const wait = 1000 / Number($("fps").value) - (performance.now() - t0);
    if (wait > 0) await new Promise((r) => setTimeout(r, wait));
  }
}

async function start() {
  try {
    status("opening camera…");
    await openCamera();
    if (running) return;
    running = true;
    const session = ++generation;
    sent = 0; tCount = performance.now();
    $("start").textContent = "Stop"; $("start").className = "stop";
    try { wake = await navigator.wakeLock?.request("screen"); } catch (e) { /* optional */ }
    loop(session);
  } catch (e) {
    status("camera error: " + e.message + (e.name === "NotAllowedError" ? " (allow camera access for this page)" : ""), "err");
  }
}

function stop() {
  running = false;
  generation++;
  upload?.abort();
  if (stream) stream.getTracks().forEach((t) => t.stop());
  stream = null;
  wake?.release?.(); wake = null;
  $("start").textContent = "Start"; $("start").className = "go";
  status("stopped");
}

$("start").onclick = () => (running ? stop() : start());
for (const id of ["dev", "res"]) $(id).onchange = () => { if (running) openCamera().catch((e) => status(e.message, "err")); };
document.addEventListener("visibilitychange", async () => {
  if (running && document.visibilityState === "visible") {
    try { wake = await navigator.wakeLock?.request("screen"); } catch (e) { /* optional */ }
  }
});
