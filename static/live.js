// The app owns the media stream and can keep the camera open after a call.
const headers = { "X-LabAgent": "1", "X-LabAgent-Voice": "astra-v4", "Content-Type": "application/sdp" };

function waitForIce(peer) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => finish(new Error("Network discovery timed out.")), 10000);
    function finish(error) {
      clearTimeout(timer);
      peer.removeEventListener("icegatheringstatechange", check);
      if (error) reject(error);
      else resolve();
    }
    function check() {
      if (peer.iceGatheringState === "complete") finish();
    }
    peer.addEventListener("icegatheringstatechange", check);
    check();
  });
}

export class LiveClient {
  constructor(onState = () => {}) {
    this.onState = onState;
    this.peer = null;
  }

  async connect(stream, paintViews) {
    if (this.peer) throw new Error("Voice is already active.");
    const mic = stream.getAudioTracks()[0];
    if (mic?.readyState !== "live") {
      throw new Error("Start the microphone and camera first.");
    }
    const peer = this.peer = new RTCPeerConnection();
    this.onState("connecting", "Connecting to GPT-Live…");
    const fail = (message) => {
      if (this.peer === peer) void this.close(message);
    };
    this.handlers = new AbortController();
    for (const track of [mic]) {
      track.addEventListener("ended", () => fail("Media input disconnected."), {
        signal: this.handlers.signal,
      });
    }
    const audio = this.audio = new Audio();
    audio.autoplay = true;
    peer.ontrack = ({ track }) => {
      if (this.peer !== peer || track.kind !== "audio") return;
      audio.srcObject = new MediaStream([track]);
      audio.play().catch(() => {
        if (this.peer !== peer) return;
        this.playbackBlocked = true;
        this.onState("playback", "Allow audio to hear replies. The microphone is still on.");
      });
    };
    peer.onconnectionstatechange = () => {
      if (["failed", "disconnected"].includes(peer.connectionState)) {
        fail("Voice connection lost.");
      }
    };
    try {
      peer.addTrack(mic, stream);
      // A single send-only track avoids renegotiation as a phone comes and goes.
      if (paintViews) {
        const view = document.createElement("canvas");
        view.width = 1024;
        view.height = 576;
        const ctx = view.getContext("2d", {alpha:false});
        const draw = () => {
          ctx.fillStyle = "#12171e";
          ctx.fillRect(0, 0, view.width, view.height);
          paintViews(ctx);
        };
        draw();
        // Leave bandwidth for RUA telemetry. Astra receives the original camera
        // frames separately, independent of this conversational preview.
        const feed = view.captureStream(3);
        this.video = feed.getVideoTracks()[0];
        peer.addTransceiver(this.video, {
          direction:"sendonly", streams:[feed],
          sendEncodings:[{maxBitrate:350000, maxFramerate:3}],
        });
        this.paintTimer = setInterval(draw, 333);
      }
      const channel = peer.createDataChannel("oai-events");
      channel.onclose = () => fail("Voice channel closed.");
      channel.onmessage = ({ data }) => {
        if (peer !== this.peer) return;
        const event = JSON.parse(data);
        if (event.type === "session.started") {
          clearTimeout(this.watchdog);
          if (!this.playbackBlocked) this.onState("connected", "Listening · Speak a command");
        } else if (event.type === "session.closed") {
          void this.close();
        } else if (event.type === "error" && event.error?.code === "responses_validation_failed") {
          fail("Reasoning tools unavailable. Check backend model access.");
        }
        // Tool execution is server-only. Never act on copies from this channel.
      };
      await peer.setLocalDescription(await peer.createOffer());
      await waitForIce(peer);
      if (peer !== this.peer) return;
      const response = await fetch("/api/live", {
        method: "POST", headers, body: peer.localDescription.sdp,
        signal: AbortSignal.timeout(50000),
      });
      const answer = await response.text();
      if (!response.ok) {
        let detail;
        try { detail = JSON.parse(answer).detail; } catch { detail = answer; }
        throw new Error(detail || "Voice connection refused.");
      }
      if (peer !== this.peer) return;
      this.ownsCall = true;
      this.watchdog = setTimeout(() => fail("Voice session timed out."), 20000);
      await peer.setRemoteDescription({ type: "answer", sdp: answer });
    } catch (error) {
      if (peer !== this.peer) return;
      await this.close(error.message);
      throw error;
    }
  }

  async playReplies() {
    if (!this.audio || !this.playbackBlocked) return;
    await this.audio.play();
    this.playbackBlocked = false;
    if (this.peer) this.onState("connected", "Listening · Speak a command");
  }

  async close(error = "") {
    if (!this.peer) return;
    const peer = this.peer;
    this.peer = null;
    clearTimeout(this.watchdog);
    clearInterval(this.paintTimer);
    this.video?.stop();
    this.video = null;
    this.playbackBlocked = false;
    this.audio.pause();
    this.audio.srcObject = null;
    this.audio = null;
    this.handlers.abort();
    const request = this.ownsCall
      ? fetch("/api/live", { method: "DELETE", headers, keepalive: true, signal: AbortSignal.timeout(5000) })
      : null;
    this.ownsCall = false;
    peer.close();
    this.onState(error ? "error" : "closed", error || "Voice disconnected.");
    if (request) await request.catch(() => {});
  }
}
