// node --test tests/test_terminal.mjs. No browser, camera, network, or motors.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../static/bench.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../static/index.html", import.meta.url), "utf8");
// Run the actual event bindings and API wrapper without starting the page's
// polling loops. The voice client and camera are replaced by in-memory stubs.
const start = source.indexOf("\nnavigate();");
assert.ok(start > 0);
const script = source.slice(0, start).replace(/^import .*;$/m, "") + [
  'page="bench";',
  'state=fixture.state;',
  'refresh=async()=>{};',
  'function connected(){ wrist={}; stream={}; lastUpload=performance.now(); }',
  'if(fixture.connected)connected();',
  'openCam=async()=>{ await fixture.open(); connected(); };',
].join("\n");

function element(tag) {
  return {
    tag, dataset: {}, value: "", textContent: "", children: [], classList:{toggle(){}},
    append(child) { this.children.push(child); },
    replaceChildren(...children) { this.children = children; },
    close() {},
  };
}

function bench({ connected = true, open = async () => {}, reply = async () => ({}), state = {}, clock=()=>10000, timers={} } = {}) {
  const nodes = Object.fromEntries([...html.matchAll(/\bid="([^"]+)"/g)].map(([, id]) => [id, element(id)]));
  const requests = [];
  const document = {
    hidden: false, getElementById: id => nodes[id], createElement: element,
    querySelectorAll: () => [], addEventListener() {},
  };
  const context = {
    document, window: { addEventListener() {} }, fixture: { connected, open, state },
    performance: { now: clock }, crypto: { randomUUID }, AbortSignal, AbortController,
    setInterval(fn,ms) { timers[ms]=fn; }, setTimeout() {}, clearTimeout() {},
    ResizeObserver: class { observe() {} }, LiveClient: class {},
    async fetch(url, { method, body, headers }) {
      const request = { url, method, body: body && JSON.parse(body), headers };
      requests.push(request);
      const data = await reply(request);
      return { ok: true, json: async () => data };
    },
  };
  runInNewContext(script, context, { filename: "bench.js" });
  nodes.cameras.value = "wrist";
  async function submit(text) {
    if (text !== undefined) nodes.instruction.value = text;
    let prevented = false;
    await nodes.viewerCommand.onsubmit({ preventDefault() { prevented = true; } });
    assert.ok(prevented);
  }
  return { nodes, requests, submit, document, poll: context.pollRun, context };
}

test("a phone outage preserves the last picture and age until a new JPEG arrives",async()=>{
  let now=10000, seq=1;
  const timers={}, drawn=[];
  const {nodes,context}=bench({timers,clock:()=>now,state:{phone:{seq:1}}});
  nodes.phoneVideo.getContext=()=>({drawImage:b=>drawn.push(b.id)});
  context.createImageBitmap=async id=>({width:720,height:1280,id,close(){}});
  context.fetch=async()=>{
    if(!seq)throw Error("Wi-Fi unavailable");
    return {ok:true,headers:{get:key=>key.endsWith("Seq")?String(seq):"100"},blob:async()=>seq};
  };
  context.phoneVisibility();
  await timers[250]();
  seq=0; now+=5000;
  await timers[250]();
  timers[500]();
  assert.equal(nodes.phoneVideo.hidden,false);
  assert.equal(nodes.phoneFeed.hidden,false);
  assert.match(nodes.phoneStatus.textContent,/Last frame · 5s/);
  seq=2;
  await timers[250]();
  assert.deepEqual(drawn,[1,2]);
});

test("the terminal sends each natural command intact, without inferring a distance or splitting steps", async () => {
  const { nodes, requests, submit } = bench();
  const commands = ["Move the arm upward.", "Lift it up move, try route and pouring it.", "Lift it 2 mm."];
  await submit("  ");
  for (const command of commands) {
    await submit("  " + command + " ");
    assert.equal(nodes.instruction.value, "");
    assert.equal(nodes.sendTask.disabled, false);
    assert.equal(nodes.instruction.readOnly, false);
  }
  assert.deepEqual(requests.map(r => r.body.instruction), commands);
  assert.equal(new Set(requests.map(r => r.body.request_id)).size, commands.length);
  for (const request of requests) {
    assert.equal(request.url, "/api/viewer-task");
    assert.equal(request.method, "POST");
    assert.equal(request.headers["X-Camera-Source"], "wrist");
    assert.equal(request.headers["X-LabAgent"], "1");
    assert.deepEqual(Object.keys(request.body).sort(), ["instruction", "request_id"]);
    assert.match(request.body.request_id, /^[\da-f-]{36}$/);
  }
});

test("stop while the camera is opening cancels the pending task, including duplicate submits", async () => {
  let release;
  const camera = new Promise(resolve => { release = resolve; });
  const { submit, nodes, requests } = bench({ connected: false, open: () => camera });
  const pending = submit("Lift the measuring cylinder.");
  assert.equal(nodes.sendTask.disabled, true);
  assert.equal(nodes.instruction.readOnly, true);
  await submit();
  await nodes.stop.onclick();
  release();
  await pending;
  assert.deepEqual(requests.map(r => [r.url, r.body]), [["/api/command", { action: "stop" }]]);
  assert.match(nodes.toast.textContent, /cancelled/i);
  assert.equal(nodes.sendTask.disabled, false);
  assert.equal(nodes.instruction.readOnly, false);
});

test("a typed stop preempts a pending viewer request even when the send button is disabled", async () => {
  let complete;
  const pending = new Promise(resolve => { complete = resolve; });
  const { submit, requests, nodes } = bench({
    reply: r => r.url === "/api/viewer-task" ? pending : { message: "Stopping" },
  });
  const motion = submit("Rotate right.");
  assert.equal(nodes.sendTask.disabled, true);
  await submit("Please, emergency stop!");
  complete({});
  await motion;
  assert.deepEqual(requests.map(r => r.url), ["/api/viewer-task", "/api/command"]);
  assert.deepEqual(requests[1].body, { action: "stop" });
});

test("duplicate submits and a lost controller reply never replay the task", async () => {
  let fail;
  const response = new Promise((resolve, reject) => { fail = reject; });
  const { submit, requests, nodes } = bench({ reply: () => response });
  const pending = submit("Raise the arm");
  await submit("Raise the arm");
  assert.equal(requests.length, 1);
  fail(new TypeError("Connection lost"));
  await pending;
  assert.equal(requests.length, 1);
  assert.match(nodes.toast.textContent, /status unknown/i);
  assert.equal(nodes.sendTask.disabled, false);
});

test("a hidden bench, a latched stop, or another active run prevents dispatch", async () => {
  for (const state of [{ latched: true }, { running: true }, {}]) {
    const { submit, requests, document } = bench({ state });
    document.hidden = !state.latched && !state.running;
    await submit("Raise it.");
    assert.equal(requests.length, 0);
  }
});

test("polling displays the viewer model, mode, time, tool statuses and final message", async () => {
  const run = {
    state: "running", started_at_ms: 1797734029819, model: "gpt-6.3-astra", mode: "fast",
    tools: [{ name: "observe_robot", status: "ok" }, { name: "run_job", status: "limited" }],
  };
  const { poll, requests, nodes, document } = bench({ reply: () => run });
  document.hidden = true;
  await poll();
  assert.equal(requests.length, 0);
  document.hidden = false;
  await poll();
  assert.equal(nodes.runState.textContent, "running");
  assert.equal(nodes.runModel.textContent, "GPT-6.3 Astra · fast");
  const time = new Date(run.started_at_ms).toLocaleTimeString("en-GB");
  assert.equal(nodes.runMessage.textContent, time + " · Astra is working in RUA.");
  const items = nodes.toolList.children;
  assert.deepEqual(items.map(item => [item.textContent, item.dataset.status, item.children[0].textContent]),
    [["observe_robot", "ok", "ok"], ["run_job", "limited", "limited"]]);
  await poll();
  assert.equal(nodes.toolList.children, items);
  run.state = "ended";
  run.message = "Controller stopped the run.";
  await poll();
  assert.equal(nodes.runState.textContent, "ended");
  assert.equal(nodes.runMessage.textContent, time + " · " + run.message);
  assert.ok(requests.every(r => r.url === "/api/viewer-run" && r.method === "GET"));
});

test("a failed poll clears stale model and tools without issuing motion", async () => {
  let online = true;
  const { poll, nodes, requests } = bench({ reply: () => {
    if (!online) throw new TypeError("Offline");
    return { state: "running", model: "gpt-6.3-astra", tools: [{ name: "preview_pose", status: "ok" }] };
  } });
  await poll();
  online = false;
  await poll();
  assert.equal(nodes.runState.textContent, "offline");
  assert.equal(nodes.runModel.textContent, "");
  assert.equal(nodes.toolList.children.length, 0);
  assert.match(nodes.runMessage.textContent, /unavailable/i);
  assert.deepEqual(requests.map(r => r.method), ["GET", "GET"]);
});
