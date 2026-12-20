// The app owns the media stream and can keep the camera open after a call.
const headers = { "X-LabAgent": "1", "X-LabAgent-Voice": "astra-v2", "Content-Type": "application/sdp" };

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

  async connect(stream) {
    if (this.peer) throw new Error("Voice is already active.");
    const mic = stream.getAudioTracks()[0];
    if (mic?.readyState !== "live") {
      throw new Error("Start the microphone and camera first.");
    }
    const peer = this.peer = new RTCPeerConnection();
    this.onState("connecting", "Connecting to GPT-Live…");
    const audio = this.audio = new Audio();
    audio.autoplay = true;
    const fail = (message) => {
      if (this.peer === peer) void this.close(message);
    };
    this.handlers = new AbortController();
    for (const track of [mic]) {
      track.addEventListener("ended", () => fail("Media input disconnected."), {
        signal: this.handlers.signal,
      });
    }
    peer.ontrack = ({ track }) => {
      if (track.kind !== "audio") return;
      audio.srcObject = new MediaStream([track]);
      audio.play().catch(() => fail("Allow audio playback and reconnect."));
    };
    peer.onconnectionstatechange = () => {
      if (["failed", "disconnected"].includes(peer.connectionState)) {
        fail("Voice connection lost.");
      }
    };
    try {
      peer.addTrack(mic, stream);
      // GPT-Live 1.1 receives audio. Astra uses the separate RUA camera feed.
      const channel = peer.createDataChannel("oai-events");
      channel.onclose = () => fail("Voice channel closed.");
      channel.onmessage = ({ data }) => {
        if (peer !== this.peer) return;
        const event = JSON.parse(data);
        if (event.type === "session.started") {
          clearTimeout(this.watchdog);
          this.onState("connected", "Listening · Astra handles robot commands.");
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

  async close(error = "") {
    if (!this.peer) return;
    const peer = this.peer;
    this.peer = null;
    clearTimeout(this.watchdog);
    this.handlers.abort();
    this.audio.pause();
    this.audio.srcObject = null;
    const request = this.ownsCall
      ? fetch("/api/live", { method: "DELETE", headers, keepalive: true, signal: AbortSignal.timeout(5000) })
      : null;
    this.ownsCall = false;
    peer.close();
    this.onState(error ? "error" : "closed", error || "Voice disconnected.");
    if (request) await request.catch(() => {});
  }
}
