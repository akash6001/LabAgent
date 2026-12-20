// Run with node --test tests/test_voice.mjs. All media and signalling stay in memory.
import assert from "node:assert/strict";
import test from "node:test";
import { LiveClient } from "../static/live.js";

class Track extends EventTarget {
  constructor(kind) {
    super();
    this.kind = kind;
    this.enabled = true;
    this.readyState = "live";
  }
  stop() { this.readyState = "ended"; }
}

class Stream {
  constructor(tracks = []) { this.tracks = [...tracks]; }
  getTracks() { return this.tracks; }
  getAudioTracks() { return this.tracks.filter(t => t.kind === "audio"); }
  getVideoTracks() { return this.tracks.filter(t => t.kind === "video"); }
}

function installMedia(t) {
  const peers = [], players = [], requests = [], paintings = [];
  const video = new Track("video");
  class Peer extends EventTarget {
    constructor() {
      super();
      peers.push(this);
      this.iceGatheringState = "complete";
      this.connectionState = "new";
    }
    addTrack(track, stream) { this.input = { track, stream }; }
    addTransceiver(track, options) { this.camera = { track, ...options }; }
    createDataChannel(name) { return this.channel = { name }; }
    async createOffer() { return { type: "offer", sdp: "local-offer" }; }
    async setLocalDescription(description) { this.localDescription = description; }
    async setRemoteDescription(description) { this.remoteDescription = description; }
    close() { this.connectionState = "closed"; }
  }
  class Player {
    constructor() {
      players.push(this);
      this.srcObject = null;
      this.muted = false;
      this.played = [];
    }
    async play() { this.played.push(this.srcObject); }
    pause() { this.paused = true; }
  }
  const document = {
    createElement(tag) {
      assert.equal(tag, "canvas");
      const canvas = {
        captureStream() { return new Stream([video]); },
        getContext(kind) {
          assert.equal(kind, "2d");
          return { canvas, fillRect() {}, drawImage(frame) { paintings.push(frame); } };
        },
      };
      return canvas;
    },
  };
  const fetch = async (url, options) => {
    requests.push({ url, ...options });
    return { ok: true, text: async () => "remote-answer" };
  };
  const mocks = { RTCPeerConnection: Peer, MediaStream: Stream, Audio: Player, document, fetch };
  for (const [name, value] of Object.entries(mocks)) {
    const original = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
    t.after(() => {
      if (original) Object.defineProperty(globalThis, name, original);
      else delete globalThis[name];
    });
  }
  return { peers, players, requests, paintings, video };
}

test("Live sends microphone and camera, plays the reply and releases the session once", async t => {
  const { peers, players, requests, paintings, video } = installMedia(t);
  const states = [];
  const client = new LiveClient((state, message) => states.push({ state, message }));
  const mic = new Track("audio");
  const input = new Stream([mic]);
  const camera = { label: "synthetic bench frame" };
  const paint = ctx => ctx.drawImage(camera, 0, 0);
  try {
    await client.connect(input, paint);
    await assert.rejects(client.connect(input, paint), /already active/i);
    assert.equal(peers.length, 1);
    assert.equal(requests.length, 1);
    const [peer] = peers;
    assert.equal(peer.input.track, mic);
    assert.equal(peer.input.stream, input);
    assert.equal(mic.enabled, true);
    assert.equal(peer.camera.track, video);
    assert.equal(peer.camera.direction, "sendonly");
    assert.equal(paintings[0], camera);
    assert.equal(requests[0].url, "/api/live");
    assert.equal(requests[0].method, "POST");
    assert.equal(requests[0].body, "local-offer");
    assert.deepEqual(peer.remoteDescription, { type: "answer", sdp: "remote-answer" });

    const voice = new Track("audio");
    await peer.ontrack({ track: voice, streams: [new Stream([voice])] });
    peer.channel.onmessage({ data: JSON.stringify({ type: "session.started" }) });
    assert.equal(states.at(-1).state, "connected");
    assert.doesNotMatch(states.at(-1).message, /silent/i);
    assert.equal(voice.enabled, true);
    assert.equal(mic.enabled, true);
    assert.equal(players.length, 1);
    const [player] = players;
    assert.equal(player.muted, false);
    assert.equal(player.srcObject.getAudioTracks()[0], voice);
    assert.ok(player.played.includes(player.srcObject));
  } finally {
    await client.close();
  }
  await client.close();
  assert.equal(client.peer, null);
  assert.equal(peers[0].connectionState, "closed");
  assert.equal(players[0].srcObject, null);
  assert.equal(players[0].paused, true);
  assert.equal(video.readyState, "ended");
  assert.equal(states.at(-1).state, "closed");
  assert.deepEqual(requests.map(r => [r.method, r.url]), [["POST", "/api/live"], ["DELETE", "/api/live"]]);
});

test("blocked autoplay can be resumed without losing the mic or starting a second call", async t => {
  const { peers, players, requests } = installMedia(t);
  const states = [];
  const client = new LiveClient(state => states.push(state));
  const mic = new Track("audio"), reply = new Track("audio");
  try {
    await client.connect(new Stream([mic]));
    const [peer] = peers, [player] = players;
    const play = player.play.bind(player);
    player.play = async () => { throw new Error("Autoplay denied"); };
    await peer.ontrack({ track: reply, streams: [] });
    peer.channel.onmessage({ data: JSON.stringify({ type: "session.started" }) });
    assert.equal(states.at(-1), "playback");
    assert.equal(client.playbackBlocked, true);
    assert.equal(mic.enabled, true);
    assert.equal(reply.enabled, true);
    player.play = play;
    await client.playReplies();
    assert.equal(states.at(-1), "connected");
    assert.equal(client.playbackBlocked, false);
    assert.equal(player.played[0].getAudioTracks()[0], reply);
    assert.equal(peers.length, 1);
    assert.equal(requests.length, 1);
  } finally {
    await client.close();
  }
});
