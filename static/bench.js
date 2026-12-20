import { LiveClient } from "./live.js";

const $ = id => document.getElementById(id);
const glyphs = {
  cube: "M12 2 3 7v10l9 5 9-5V7L12 2ZM3 7l9 5 9-5M12 12v10",
  stop: "M7 3h10l4 4v10l-4 4H7l-4-4V7z M9 9h6v6H9z",
  focus:"M3 8V3h5m8 0h5v5m0 8v5h-5M8 21H3v-5 M8 12a4 4 0 1 0 8 0a4 4 0 1 0-8 0",
  book:"M5 3h15v18H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2 M3 19q0-2 2-2h15 M8 3v14m4-9h4",
  camera:"M3 6h12q1 0 1 1v10q0 1-1 1H3q-1 0-1-1V7q0-1 1-1M16 10l6-4v12l-6-4",
  arm:"M4 21h14M7 21v-4h8v4 M8 17l-3-7a3 3 0 0 1 2-4l9-3a2.5 2.5 0 0 1 2 5l-8 2 3 7 M17 8l2 3-2 3 2 2m0-5h3v3",
  mic:"M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4m-3 0h6",
  plus:"M12 5v14M5 12h14",
  refresh:"M20 10a8 8 0 1 0-2 8M20 4v6h-6",
  lock:"M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 15v2",
  tune:"M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0m6 10a2 2 0 1 0 4 0a2 2 0 1 0-4 0",
  path:"M6 17a2.5 2.5 0 1 0 .01 0M17 3a2.5 2.5 0 1 0 .01 0M6 17h11a3 3 0 0 0 0-6H6a3 3 0 0 1 0-6h8",
};
function icon(el, label) {
  if (label !== undefined) el.textContent = label;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", glyphs[el.dataset.icon]);
  svg.append(path); el.prepend(svg);
}
document.querySelectorAll("[data-icon]").forEach(el => icon(el));
const element = (tag, text) => {
  const el = document.createElement(tag); el.textContent = text; return el;
};
let timer;
function toast(message) {
  clearTimeout(timer);
  $("toast").textContent = message; $("toast").hidden = false;
  timer = setTimeout(() => $("toast").hidden = true, 6200);
}
async function api(path, body, type="application/json") {
  const r = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: {"X-LabAgent":"1", "Content-Type":type, "X-Camera-Source":wrist?"wrist":"usb"},
    body: body && type === "application/json" ? JSON.stringify(body) : body,
    signal: AbortSignal.timeout(path==="viewer-task"?150000:["state","frame","viewer-run"].includes(path)?2400:body?.action==="stop"?4500:18000),
  });
  const data = await r.json();
  if (!r.ok) throw Error(typeof data.detail === "string" ? data.detail : "Check the submitted values.");
  return data;
}
const cmd = (action, fields={}) => api("command", {action, ...fields});
function click(id, fn) {
  $(id).onclick = async () => {
    if ($(id).dataset.working) return;
    $(id).dataset.working = "yes";
    try { await fn(); } catch (e) { toast(e.message); }
    finally { delete $(id).dataset.working; refresh(); }
  };
}
let state, page, stream, mic, wrist, opening, voiceState="closed", selected, previewURL, lastEvent, lastPose;
let retryVoice, retryDelay=1000, keepVoice=false;
const video=$("video"), frame = document.createElement("canvas"), overlay=$("overlay");
const voice = new LiveClient((status, detail) => {
  voiceState=status;
  $("voiceStatus").textContent=detail;
  const listening=status==="connected"||status==="playback";
  if(listening) retryDelay=1000;
  $("wave").classList.toggle("on",listening);
  if (status==="error" && keepVoice && mic?.getAudioTracks()[0]?.readyState==="live") {
    clearTimeout(retryVoice);
    $("voiceStatus").textContent="Voice reconnecting · Mic on";
    retryVoice=setTimeout(reconnectVoice,retryDelay);
    retryDelay=Math.min(15000,retryDelay*2);
  } else if (["closed","error"].includes(status)) {
    releaseMic();
  }
  icon($("voice"),keepVoice?"End voice control":"Start voice control");
  $("voice").setAttribute("aria-pressed",String(keepVoice));
  $("voice").disabled=false;
});
function releaseMic(){
  keepVoice=false;
  clearTimeout(retryVoice);
  mic?.getTracks().forEach(t=>t.stop());
  mic=null;
}
async function reconnectVoice(){
  if(!keepVoice||voice.peer)return;
  if(mic?.getAudioTracks()[0]?.readyState!=="live"){
    await endVoice();
    toast("Microphone disconnected.");
    return;
  }
  try {await voice.connect(mic,paintViews);}
  catch(e){if(keepVoice)toast(e.message);}
}
async function endVoice(){
  const closing=voice.close();
  releaseMic();
  icon($("voice"),"Start voice control");
  $("voice").setAttribute("aria-pressed","false");
  $("voiceStatus").textContent="Voice disconnected.";
  await closing;
}
document.addEventListener("pointerdown",()=>{
  if(voice.playbackBlocked)void voice.playReplies().catch(()=>toast("Allow audio playback in this tab."));
});
async function chooseCamera(){
  const devices=(await navigator.mediaDevices.enumerateDevices()).filter(d=>d.kind==="videoinput");
  const id=wrist?"wrist":stream?.getVideoTracks()[0]?.getSettings().deviceId || $("cameras").value;
  $("cameras").replaceChildren(new Option("RUA LiveKit · Wrist camera","wrist"),new Option("Default USB camera",""),...devices.filter(d=>d.deviceId)
    .map((d,i)=>new Option(d.label || "Camera "+(i+1), d.deviceId)));
  $("cameras").value=id;
}
function draw(tags){
  const ctx=overlay.getContext("2d");
  ctx.clearRect(0,0,overlay.width,overlay.height);
  ctx.lineWidth=Math.max(2,overlay.width/500); ctx.strokeStyle="#51f1dc"; ctx.fillStyle="#51f1dc";
  ctx.font="bold "+Math.max(16,overlay.width/55)+"px sans-serif";
  for(const [id,tag] of Object.entries(tags)){
    ctx.beginPath();
    for(const [x,y] of tag.corners)ctx.lineTo(x,y);
    ctx.closePath();ctx.stroke();ctx.fillText(id,tag.corners[0][0],tag.corners[0][1]-6);
  }
}
let lastPreview=0, lastDecoded=0, lastUpload=0, frameError="";
function invalidateFeed() {
  lastDecoded=lastUpload=0;
  frameError="";
  draw({});
  $("resolution").textContent="";
  $("camstate").classList.remove("on");
  $("reference").hidden=true; $("noPreview").hidden=false;
  $("authorize").disabled=$("calibrate").disabled=$("observe").disabled=true;
}
// Browsers can suspend video frame callbacks in hidden tabs or on the notebook page.
// Only retry a visible, previously playing stream. The server independently guards motion.
document.addEventListener("visibilitychange",()=>{
  if(lastDecoded)lastDecoded=performance.now();
});
setInterval(()=>{
  if(!stream || !lastDecoded || document.hidden || page==="notebook")return;
  if(performance.now()-lastDecoded<5000)return;
  lastDecoded=0;
  if(wrist)void wrist.retry("Wrist video stalled.");
  else {void closeCam();toast("USB video stalled. Check the camera and start it again.");}
},500);
async function sendFrame(current){
  if (current!==stream || video.readyState<2 || !video.videoWidth) return;
  const captured=performance.now();
  if (frame.width!==video.videoWidth || frame.height!==video.videoHeight) {
    overlay.width=frame.width=video.videoWidth;
    overlay.height=frame.height=video.videoHeight;
    $("resolution").textContent=frame.width+" × "+frame.height;
  }
  frame.getContext("2d").drawImage(video,0,0);
  const jpeg=await new Promise(resolve=>frame.toBlob(resolve,"image/jpeg",0.92));
  if(!jpeg||current!==stream)return;
  if(page==="setup" && performance.now()-lastPreview>420){
    lastPreview=performance.now();
    if(previewURL)URL.revokeObjectURL(previewURL);
    $("reference").src=previewURL=URL.createObjectURL(jpeg);
    $("reference").hidden=false; $("noPreview").hidden=true;
  }
  const result=await api("frame",jpeg,"image/jpeg");
  if(current===stream) {
    lastUpload=captured;
    frameError="";
    draw(result.tags);
  }
}
function sample(current){
  if(current!==stream)return;
  const next=async ()=>{
    if(current!==stream)return;
    lastDecoded=performance.now();
    try{await sendFrame(current);}catch(e){
      if(current!==stream)return;
      frameError=e.message; lastUpload=0; draw({});
      $("camstate").textContent=frameError;
    }
    if(current===stream)setTimeout(()=>sample(current),165);
  };
  // A stalled stream cannot refresh the interlock by resending its last image.
  video.requestVideoFrameCallback(next);
}
async function openCam(){
  if(opening)return opening;
  if(wrist&&!stream)throw Error("Reconnecting wrist camera. Wait for live video.");
  if(stream)return;
  $("openCam").disabled=$("setupCam").disabled=$("cameras").disabled=true;
  $("camhint").textContent="Connecting to camera…";
  opening=startFeed();
  try{await opening;}catch(e){await closeCam(); throw e;}
  finally{opening=null; $("openCam").disabled=$("setupCam").disabled=false;pickSource();}
}
function pickSource(){
  const rua=$("cameras").value==="wrist";
  icon($("openCam"),rua?"Connect wrist camera":"Start USB camera");
  $("camhint").textContent=rua?"RUA LiveKit · Receive video only":"Use a fixed view of the whole bench";
}
$("cameras").onchange=pickSource;
async function startFeed(){
  if(!video.requestVideoFrameCallback) throw Error("Open localhost in current Chrome or Edge.");
  const deviceId=$("cameras").value;
  if(deviceId==="wrist"){
    const {watchCamera}=await import("./rua-camera.js");
    wrist=await watchCamera({
      async onLost(reason){
        stream=null;
        invalidateFeed();
        // Keep the last decoded image on the display only, never upload it again.
        if(frame.width&&frame.height&&overlay.width===frame.width){
          overlay.getContext("2d").drawImage(frame,0,0);
        }
        $("camstate").textContent="Last wrist frame · Reconnecting";
        video.srcObject=null;
        if(state?.running)void stop();
        toast(reason);
      },
      async onReconnect(handle){
        if(wrist!==handle)return;
        const current=stream=handle.stream;
        await displayFeed(current);
        if(current===stream)toast("Wrist video restored.");
      },
      onRetry(reason){$("camstate").textContent="Last wrist frame · Reconnecting";$("camstate").title=reason;},
    });
    stream=wrist.stream;
  }else{
    stream=await navigator.mediaDevices.getUserMedia({video:{width:{ideal:1280},height:{ideal:720},
      ...(deviceId?{deviceId:{exact:deviceId}}:{})}});
  }
  await displayFeed(stream);
}
async function displayFeed(current){
  if(!wrist)current.getVideoTracks()[0].onended=()=>{if(current===stream)closeCam();};
  video.srcObject=current;
  moveVideo();
  let timer;
  try {
    await Promise.race([
      video.play(),
      new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error("No playable camera video. Check the feed.")),10000);}),
    ]);
  } finally {clearTimeout(timer);}
  if(current!==stream)return;
  $("standby").hidden=true; $("camrow").hidden=false;
  $("camstate").textContent="Connecting camera"; $("setupCam").textContent="Stop camera";
  $("cameras").disabled=true;
  await sendFrame(current);
  if(current!==stream)return;
  lastDecoded=performance.now();
  sample(current);
  if(!wrist)await chooseCamera();
}
async function closeCam(){
  const old=stream, oldWrist=wrist;
  stream=wrist=null;
  invalidateFeed();
  if(page==="setup"){video.classList.remove("previewVideo");overlay.before(video);}
  if(old && (state?.running))void stop();
  if(oldWrist)oldWrist.close();else old?.getTracks().forEach(t=>t.stop());
  video.srcObject=null;
  $("standby").hidden=false; $("camrow").hidden=true; $("setupCam").textContent="Start camera";
  $("camstate").textContent="Camera off"; $("resolution").textContent="";
  $("cameras").disabled=false;$("reference").hidden=true;$("noPreview").hidden=false;
}
click("openCam",openCam);click("closeCam",closeCam);
click("setupCam",async()=>{
  if(stream||wrist)return closeCam();
  $("preview").prepend(video);video.classList.add("previewVideo");
  try{await openCam();}finally{if(!stream)moveVideo();}
});
function moveVideo(){
  if(page==="setup" && stream){
    if(video.parentNode!==$("preview"))$("preview").prepend(video);
    video.classList.add("previewVideo");
  }else if(video.nextElementSibling!==overlay){
    overlay.before(video);video.classList.remove("previewVideo");
  }
}
function paintViews(ctx){
  if(document.hidden)return;
  const phone=$("phoneVideo");
  const second=!phone.hidden && !$("phoneFeed").hidden && performance.now()<phoneDeadline;
  const primary=stream && video.readyState>=2 && lastDecoded && performance.now()-lastDecoded<1500;
  function draw(source,label,x,width){
    const w=source.videoWidth||source.width, h=source.videoHeight||source.height;
    if(!w||!h)return;
    const scale=Math.min(width/w,540/h);
    ctx.drawImage(source,x+(width-w*scale)/2,36+(540-h*scale)/2,w*scale,h*scale);
    ctx.fillStyle="#ffffff";
    ctx.font="bold 20px system-ui";
    ctx.fillText(label,x+12,25);
  }
  const split=second && phone.width<phone.height?656:512;
  if(primary)draw(video,wrist?"RUA wrist":"Bench USB",0,second?split:1024);
  if(second)draw(phone,"External phone",split,1024-split);
}
let voiceGeneration=0;
$("voice").onclick=async()=>{
  const turn=++voiceGeneration;
  if(keepVoice||voice.peer)return endVoice();
  if(!state?.gpt)return toast("Set OPENAI_API_KEY and restart LabAgent.");
  if(state?.connected)return toast("Voice is running in another tab.");
  keepVoice=true;
  icon($("voice"),"End voice control");
  $("voice").setAttribute("aria-pressed","true");
  $("voiceStatus").textContent="Connecting microphone…";
  if(!stream&&!wrist)openCam().catch(e=>toast(e.message));
  try{
    const input=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
    if(turn!==voiceGeneration||!keepVoice){input.getTracks().forEach(t=>t.stop());return;}
    mic=input;
    await voice.connect(mic,paintViews);
  }catch(e){
    if(turn!==voiceGeneration)return;
    if(!mic)await endVoice();
    toast(e.message);
  }
};
window.addEventListener("pagehide",()=>{void endVoice();void closeCam();});
const poses={
  home:"Start with the jaws open, clear of the stand.",
  approach:"Move to the approach above the tube.",
  grasp:"Position open jaws around the empty tube.",
  lift:"Close on the tube and lift it clear of the stand.",
  above:"Hold it upright over the open cup.",
  tilt:"Roll clockwise from Above, looking from wrist to fingertips. Keep the lip over the open cup.",
  return:"Retrace above, lift and grasp. Release in the stand, then return via approach to home.",
};
function showTeaching(t){
  const signature=JSON.stringify(t);
  if(signature===lastPose)return;
  lastPose=signature;
  $("poses").replaceChildren(...Object.entries(poses).map(([key,hint],i)=>{
    const li=document.createElement("li"), desc=document.createElement("div");
    const done=t.poses.includes(key)||t.saved;
    li.className=done?"done":key===t.next?"next":"";
    desc.append(element("b",key[0].toUpperCase()+key.slice(1)),element("small",hint));
    li.append(element("span",done?"✓":i+1),desc,element("span",t.openings[key]?.toFixed(3)||""));
    return li;
  }));
  $("record").textContent=t.saved?"Path saved":"Record "+t.next;
  $("record").hidden=!t.saved&&!t.next;$("record").disabled=t.saved;
  $("discard").hidden=t.saved||!t.poses.length;$("savePath").hidden=t.saved||!!t.next;
}
function dialog(title,content,button,handler){
  $("dialogTitle").textContent=title;
  $("contents").innerHTML=content;
  $("confirm").textContent=button; $("confirm").hidden=!handler;
  $("dialogForm").onsubmit=async e=>{
    e.preventDefault();$("confirm").disabled=true;
    try{await handler(new FormData(e.target));$("modal").close();await refresh();}
    catch(err){$("modal").close();toast(err.message);}
    finally{$("confirm").disabled=false;}
  };
  $("modal").showModal();
}
$("cancel").onclick=()=>$("modal").close();
click("record",async()=>{
  const target=state.teacher.next;
  $("record").disabled=true;
  try{await cmd("record",{pose:target}); toast("Captured "+target+".");}
  finally{$("record").disabled=false;}
});
click("discard",()=>dialog("Discard recorded poses?","<p>This clears the unsaved draft only.</p>","Discard draft",()=>cmd("discard")));
$("savePath").onsubmit=async e=>{
  e.preventDefault();
  const fields=Object.fromEntries(new FormData(e.target));
  try{await cmd("save",{...fields,checked:true});await cmd("probe");await refresh();}
  catch(err){toast(err.message);}
};
click("calibrate",()=>dialog("Save this bench layout?",
  "<p>Keep the arm at rest and both containers in the exact taught positions. Marker checks will be required on future runs.</p>",
  "Save reference",()=>cmd("calibrate")));
click("refresh",async()=>{ $("robot").textContent="Checking feedback…";await cmd("probe"); });
click("observe",async()=>toast((await cmd("observe")).message));
function trialForm(trial){
  const fields = '<label>Trial name<input name="title" maxlength="160" placeholder="Optional"></label>'+
    '<label>Vinegar added (mL)<input name="vinegar_ml" type="number" min="0" step="any" placeholder="Unknown"></label>'+
    '<label>Bubbles counted in the first 10 seconds<input name="bubbles" type="number" min="0" step="1" placeholder="Unknown"></label>'+
    '<label>Baking soda (g)<input name="mass" type="number" min="0" step="any" placeholder="Unknown"></label>'+
    '<p>Leave unknown amounts blank. Enter zero only if you measured zero.</p>';
  dialog(trial?"Edit trial "+trial.id:"New trial",fields,trial?"Save changes":"Create trial",async data=>{
    const value=key=>data.get(key)===""?null:Number(data.get(key));
    const values={title:data.get("title").trim(), mass:value("mass"), vinegar_ml:value("vinegar_ml"), bubbles:value("bubbles")};
    if(trial)await cmd("update_trial",{trial:trial.id,...values});
    else {await cmd("new",values);selected=null;}
    if(page==="notebook")await notebook();
  });
  const inputs=$("dialogForm").elements;
  for(const key of ["title","vinegar_ml","bubbles","mass"])inputs.namedItem(key).value=trial?.[key]??"";
  const mass=inputs.namedItem("mass");
  mass.oninput=()=>mass.setCustomValidity(mass.valueAsNumber===0?"Use a positive mass or leave this blank.":"");
}
click("new",()=>trialForm());
click("newFromBook",()=>trialForm());
click("editTrial",()=>trialForm(openTrial));
click("addMeasurements",()=>trialForm(openTrial));
click("archiveTrial",()=>{
  const trial=openTrial.id;
  dialog("Archive trial "+trial+"?",
    "<p>Its measurements will leave the graph. You can restore the trial and its entries from the archive.</p>",
    "Archive trial",async()=>{await cmd("archive",{trial});selected=null;await notebook();});
});
let stopGeneration=0;
async function stop(){
  stopGeneration++;
  $("modal").close();
  try{toast((await cmd("stop")).message);}catch{toast("Stop unconfirmed. Use the independent physical cutoff.");}
  await refresh();
}
$("stop").onclick=stop;
let sending=false;
const stopWords=/^(?:please[\s,]+)?(?:emergency\s+)?(?:stop|halt|abort|cancel|pause)\b/i;
$("instruction").onkeydown=event=>{
  if(event.key==="Enter"&&!event.isComposing&&stopWords.test(event.currentTarget.value.trim())){
    event.preventDefault();
    event.currentTarget.value="";
    void stop();
  }
};
$("viewerCommand").onsubmit=async event=>{
  event.preventDefault();
  const field=$("instruction"), instruction=field.value.trim();
  if(!instruction)return;
  if(stopWords.test(instruction)){
    field.value="";
    await stop();
    return;
  }
  if(sending)return;
  const generation=stopGeneration, started=performance.now();
  sending=true;
  $("sendTask").disabled=true;
  field.readOnly=true;
  try{
    if(state?.latched)throw Error("Stop is engaged. Inspect the arm and grip in person before using Review stop.");
    if(state?.running)throw Error("A task is in progress. No command was queued.");
    if(!stream&&$("cameras").value==="wrist")await openCam();
    if(generation!==stopGeneration||document.hidden||page!=="bench"||performance.now()-started>8000)
      throw Error("Instruction cancelled before dispatch.");
    if(!wrist||!stream||!lastUpload||performance.now()-lastUpload>=1750)
      throw Error("Connect the live RUA wrist camera first.");
    field.value="";
    field.readOnly=false;
    const result=await api("viewer-task",{request_id:crypto.randomUUID(),instruction});
    if(result.error)toast(result.error);
  }catch(error){
    toast(error.name==="TimeoutError"||error.name==="TypeError"?
      "Run status unknown. Check RUA before sending another command.":error.message);
  }finally{
    sending=false;
    field.readOnly=false;
    $("sendTask").disabled=false;
    void refresh();
  }
};
let lastRun;
async function pollRun(){
  if(document.hidden||page!=="bench")return;
  const run=await api("viewer-run").catch(()=>({state:"offline"}));
  const key=JSON.stringify(run);
  if(key===lastRun)return;
  lastRun=key;
  $("runState").textContent=run.state;
  const model=run.model==="gpt-6.3-astra"?"GPT-6.3 Astra":run.model;
  $("runModel").textContent=[model,run.mode].filter(Boolean).join(" · ");
  $("toolList").replaceChildren(...(run.tools||[]).map(tool=>{
    const item=element("li",tool.name);
    item.dataset.status=tool.status;
    item.append(element("small",tool.status));
    return item;
  }));
  const time=run.started_at_ms?new Date(run.started_at_ms).toLocaleTimeString("en-GB")+" · ":"";
  $("runMessage").textContent=time+(run.message||({
    idle:"Waiting for a request.",offline:"Viewer unavailable. Check RUA.",running:"Astra is working in RUA.",stopping:"Stop requested."
  })[run.state]);
}
async function watchRun(){
  try{await pollRun();}finally{setTimeout(watchRun,1100);}
}
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!e.repeat){e.preventDefault();void stop();}});
click("reset",()=>dialog("Review the stopped run",
  '<p>Check the last command in RUA. A step may have acted even if its reply was lost. Clearing this stop never resumes motion.</p><label><input required type="checkbox">I verified the actual arm, grip and vessel state.</label>',
  "Clear software stop",()=>cmd("reset",{checked:true})));
click("authorize",async()=>{
  if(state.approved && state.source==="panel")return cmd("pour");
  dialog("Manual pick & pour",
    '<p>Move along the taught path once. Keep the physical cutoff ready.</p><label><input required type="checkbox">I verified the grip, tube, open cup, tray and clear path. No other operator is controlling the arm.</label>',
    "Run once",async()=>{await cmd("approve",{checked:true,source:"panel"});await cmd("pour");});
});
function rows(events,editable=false){
  return events.map(e=>{
    const row=element("div","");
    row.className="row"+(["fault","refused","stop","live_error"].includes(e.kind)?" warn":"");
    row.append(element("time",new Date(e.at).toLocaleTimeString("en-GB")),
      element("strong",e.kind.replace("_"," ")),element("span",e.message));
    if(e.image){
      const a=element("a","Image ↗");a.href="/api/evidence/"+e.image;a.target="_blank";row.append(a);
    }
    if(e.kind==="report"){
      const view=element("button","View report");view.onclick=()=>viewReport(e.details.id).catch(err=>toast(err.message));row.append(view);
    }
    if(editable&&e.kind==="note"){
      const edit=element("button","Edit"), remove=element("button","Delete");
      edit.onclick=()=>{
        dialog("Edit note",'<label>Observation<textarea name="note" rows="5" maxlength="2000" required></textarea></label>',"Save note",async data=>{
          await cmd("update_note",{entry_id:e.id,note:data.get("note").trim()});
          await notebook();
        });
        $("dialogForm").elements.namedItem("note").value=e.message;
      };
      remove.onclick=()=>dialog("Delete this note?","<p>This removes the note from this trial.</p>","Delete note",
        async()=>{await cmd("delete_note",{entry_id:e.id});await notebook();});
      row.append(edit, remove);
    }
    return row;
  });
}
async function viewReport(id){
  const url="/api/reports/"+Number(id);
  const r=await fetch(url);
  if(!r.ok)throw Error("Could not read report.");
  const report=await r.text();
  dialog("Experiment report","<pre></pre><a>Download report and evidence (.zip)</a>","");
  const text=$("contents").querySelector("pre");
  text.textContent=report;
  if(report.includes("vinegar-bubbles.svg")){
    const chart=document.createElement("img");
    chart.src=url+"/chart.svg";
    chart.alt="Vinegar added and bubble counts when this report was generated";
    text.after(chart);
  }
  $("contents").querySelector("a").href=url+"?download=true";
}
let openTrial, bookRequest=0, graphPoints=[], graphKey="";
const trialLabel=t=>"Trial "+t.id+(t.title?" · "+t.title:"");
function selectTrial(id){
  selected=Number(id);
  notebook().catch(e=>toast(e.message));
}
async function notebook(){
  const request=++bookRequest;
  const data=await api("notebook"+(selected?"?trial="+Number(selected):""));
  if(request!==bookRequest)return;
  const current=data.current??data.trials[0]?.id;
  if(selected&&!data.trials.some(t=>t.id===selected)){
    selected=null;
    return notebook();
  }
  selected=selected??current;
  const t=data.trials.find(t=>t.id===selected);
  if(openTrial?.id!==t?.id)$("addNote").reset();
  openTrial=t;
  $("trials").replaceChildren(...data.trials.map(trial=>new Option(
    trialLabel(trial)+(trial.id===current?" · Current":"")+" · "+new Date(trial.started).toLocaleString(),trial.id)));
  $("trials").value=selected??"";
  $("editTrial").disabled=$("archiveTrial").disabled=$("report").disabled=!t;
  $("vinegarVolume").textContent=t?.vinegar_ml==null?"—":t.vinegar_ml+" mL";
  $("bubbleCount").textContent=t?.bubbles??"—";
  $("sodaMass").textContent=t?.mass==null?"—":t.mass+" g";
  $("entries").replaceChildren(...rows(data.entries,true));
  $("addNote").hidden=!t;
  const archive=data.archived??[];
  $("archiveList").hidden=!archive.length;
  $("archiveTitle").textContent="Archived trials ("+archive.length+")";
  $("archived").replaceChildren(...archive.map(item=>{
    const row=element("div",""), restore=element("button","Restore");
    row.className="between";
    row.append(element("span",trialLabel(item)),restore);
    restore.onclick=async()=>{
      restore.disabled=true;
      try{await cmd("restore",{trial:item.id});selectTrial(item.id);}
      catch(e){toast(e.message);restore.disabled=false;}
    };
    return row;
  }));
  graphPoints=(data.points??[]).filter(p=>Number.isFinite(p.vinegar_ml)&&Number.isFinite(p.bubbles));
  drawGraph();
}
$("trials").onchange=()=>selectTrial($("trials").value);
click("reload",notebook);
click("report",async()=>{const r=await cmd("report",{trial:openTrial.id});await notebook();await viewReport(r.report_id);});
$("addNote").onsubmit=async e=>{
  e.preventDefault();
  const trial=openTrial.id;
  try{await cmd("note",{trial,note:e.target.elements.note.value});if(openTrial?.id===trial)e.target.reset();await notebook();}
  catch(err){toast(err.message);}
};
function drawGraph(){
  const plot=$("bubblePlot"), w=plot.clientWidth, h=plot.clientHeight;
  if(!w||!h)return;
  const key=JSON.stringify([w,h,openTrial?.id,graphPoints]);
  if(graphKey===key)return;
  graphKey=key;
  const n=graphPoints.length;
  $("graphCount").textContent=n+" plotted trial"+(n===1?"":"s");
  $("emptyGraph").hidden=n>0;
  $("graphData").hidden=!n;
  $("graphReadout").hidden=!n;
  const active=graphPoints.find(p=>p.id===openTrial?.id);
  const describe=p=>trialLabel(p)+" · "+p.vinegar_ml+" mL · "+p.bubbles+" bubble"+(p.bubbles===1?"":"s")+" in 10 s";
  const readout=p=>$("graphReadout").textContent=p?describe(p):"Select a point to open its trial.";
  readout(active);
  plot.replaceChildren();
  plot.setAttribute("viewBox",[0,0,w,h].join(" "));
  function shape(tag,attrs,text,parent=plot){
    const node=document.createElementNS("http://www.w3.org/2000/svg",tag);
    for(const [name,value] of Object.entries(attrs))node.setAttribute(name,value);
    if(text!=null)node.textContent=text;
    parent.append(node);
    return node;
  }
  const x0=64, x1=w-26, y0=h-54, y1=18;
  function step(field,ticks,fallback){
    const max=graphPoints.reduce((m,p)=>Math.max(m,p[field]),0);
    if(!max)return fallback;
    const raw=max/ticks, unit=10**Math.floor(Math.log10(raw));
    const interval=unit*[1,2,2.5,5,10].find(v=>v*unit>=raw);
    return field==="bubbles"?Math.max(1,Math.ceil(interval)):interval;
  }
  const nx=w<430?4:5, ny=5, dx=step("vinegar_ml",nx,10), dy=step("bubbles",ny,10);
  const tick=v=>Number(v.toPrecision(6)).toLocaleString(undefined,{maximumSignificantDigits:6,notation:v>9999?"compact":"standard"});
  for(let i=0;i<=nx;i++){
    const x=x0+i*(x1-x0)/nx;
    shape("line",{x1:x,y1,x2:x,y2:y0,class:i?"grid":"axis"});
    shape("text",{x,y:y0+20},tick(i*dx));
  }
  for(let i=0;i<=ny;i++){
    const y=y0-i*(y0-y1)/ny;
    shape("line",{x1:x0,y1:y,x2:x1,y2:y,class:i?"grid":"axis"});
    shape("text",{x:x0-10,y:y+4,class:"yTick"},tick(i*dy));
  }
  shape("text",{x:(x0+x1)/2,y:h-7,class:"caption"},"Vinegar added (mL)");
  shape("text",{transform:"translate(14 "+(y0+y1)/2+") rotate(-90)",class:"caption"},"Bubbles in first 10 s");
  $("pointTable").replaceChildren(...graphPoints.map(p=>{
    const label=describe(p);
    const x=x0+p.vinegar_ml/(dx*nx)*(x1-x0), y=y0-p.bubbles/(dy*ny)*(y0-y1);
    const group=shape("g",{
      role:"button",tabindex:"0","aria-label":"Open "+label,
      transform:"translate("+x+" "+y+")",class:p===active?"point selected":"point"
    });
    shape("title",{},label,group);
    shape("circle",{r:15,fill:"transparent"},null,group);
    shape("circle",{r:7,class:"mark"},null,group);
    group.onpointerenter=group.onfocus=()=>readout(p);
    group.onpointerleave=group.onblur=()=>readout(active);
    group.onclick=()=>selectTrial(p.id);
    group.onkeydown=e=>{
      if(e.key==="Enter"||e.key===" "){e.preventDefault();selectTrial(p.id);}
    };
    const button=element("button",label);
    button.onclick=()=>selectTrial(p.id);
    return button;
  }));
}
new ResizeObserver(drawGraph).observe($("bubblePlot"));
// The second view never updates the primary camera interlock.
let phoneOnline=false, phoneSeq=null, phoneRequest, phoneDeadline=0, phoneReceived=null;
function phoneLabel(){
  if(phoneReceived===null)return;
  const age=Math.max(0,performance.now()-phoneReceived);
  const fresh=age<1500 && phoneOnline;
  $("phoneStatus").classList.toggle("on",fresh);
  $("phoneStatus").textContent=fresh?"Phone cam / Bench":"Last frame · "+Math.floor(age/1000)+"s ago";
  compareVisibility();
}
setInterval(phoneLabel,500);
function compareVisibility(){
  $("comparePanel").hidden=!wrist||$("phoneVideo").hidden;
  $("compareViews").disabled=!!$("compareViews").dataset.working||!stream||!lastUpload||performance.now()-lastUpload>=1750||performance.now()>=phoneDeadline;
}
click("compareViews",async()=>{
  const button=$("compareViews"), result=$("comparison");
  button.disabled=true;
  result.hidden=false;
  result.textContent="Inspecting both views…";
  try{
    const {observation}=await cmd("compare_views");
    result.textContent=new Date().toLocaleTimeString("en-GB")+" · "+observation;
  }catch(e){result.textContent=e.message;}
  finally{button.disabled=false;}
});
function phoneVisibility(){
  if(document.hidden||page!=="bench"){
    phoneRequest?.abort();
    return;
  }
  if(phoneOnline||state?.phone?.seq>0||phoneReceived!==null)$("phoneFeed").hidden=false;
  if(!state?.phone?.seq)phoneSeq=null;
  phoneLabel();
  compareVisibility();
}
document.addEventListener("visibilitychange",phoneVisibility);
setInterval(async()=>{
  if(phoneRequest||$("phoneFeed").hidden||document.hidden)return;
  phoneRequest=new AbortController();
  const started=performance.now();
  let bitmap;
  try{
    const response=await fetch("/api/phone-frame?latest=true",{
      headers:{"X-LabAgent":"1"},cache:"no-store",
      signal:AbortSignal.any([phoneRequest.signal,AbortSignal.timeout(1200)])
    });
    const seq=response.headers.get("X-Phone-Seq");
    const stamp=response.headers.get("X-Phone-Age-Ms");
    const age=Number(stamp);
    if(!response.ok||!seq||!stamp||!Number.isFinite(age)||age<0)return;
    if(seq===phoneSeq&&!$("phoneVideo").hidden)return;
    bitmap=await createImageBitmap(await response.blob());
    if(phoneRequest.signal.aborted)return;
    const canvas=$("phoneVideo");
    if(canvas.width!==bitmap.width||canvas.height!==bitmap.height){
      canvas.width=bitmap.width;canvas.height=bitmap.height;
    }
    canvas.getContext("2d").drawImage(bitmap,0,0);
    phoneSeq=seq;
    phoneReceived=started-age;
    phoneDeadline=phoneReceived+1500;
    canvas.hidden=false;
    $("phoneWaiting").hidden=true;
    phoneLabel();
  }catch{phoneLabel();}
  finally{bitmap?.close();phoneRequest=null;}
},250);
function renderDryTrial(trial){
  $("dryTrial").hidden=!trial?.enabled;
  if(!trial?.enabled)return;
  // The state poll repeats every 800 ms. Announce only changed observations.
  const set=(id,value)=>{
    if($(id).textContent!==value)$(id).textContent=value;
  };
  const count=value=>Number.isSafeInteger(value)&&value>=0?String(value):"—";
  set("dryAttempts",count(trial.attempts));
  set("drySuccesses",count(trial.successes));
  set("dryFailures",count(trial.failures));
  set("dryUnverified",count(trial.unverified));
  set("dryChecks",count(trial.checks)+(trial.checks===1?" camera check":" camera checks"));
  set("dryStatus",trial.status||"");
  set("dryObservation",trial.observation||"Waiting for the first observation.");
  set("dryReason",trial.reason||"");
  $("dryReason").hidden=!trial.reason;
  const captured=Date.parse(trial.captured_at);
  $("dryTime").hidden=!Number.isFinite(captured);
  if(Number.isFinite(captured)){
    const date=new Date(captured);
    $("dryTime").dateTime=date.toISOString();
    $("dryTime").title=date.toLocaleString();
    set("dryTime",date.toLocaleTimeString("en-GB"));
  }
}
function render(s){
  renderDryTrial(s.dry_trial);
  phoneOnline=!!s.phone?.online;
  phoneVisibility();
  const t=s.teacher,robot=s.robot;
  if(s.models)$("route").title="GPT-Live 1.2 → "+(s.models.robot==="gpt-6.3-astra"?"GPT-6.3 Astra":s.models.robot)+" · "+s.models.mode;
  $("trialnum").textContent="Trial "+s.trial;
  $("alarm").hidden=!s.latched;$("reset").disabled=s.running;
  $("phase").textContent=s.latched?"Stopped":s.approved?"Authorized":s.phase;
  $("phase").classList.toggle("on",!!(s.running||s.approved)&&!s.latched);
  const link=s.link;
  $("jawValue").textContent=link?.online&&Number.isFinite(link.opening)?(100*link.opening).toFixed(1):"—";
  $("stageXYZ").textContent=link?.online&&link.xyz_mm?
    link.xyz_mm.map((v,i)=>"XYZ"[i]+" "+v.toFixed(1)).join("  ")+" mm":"X —  Y —  Z —";
  $("armName").textContent=link?.arm||robot.arm||"SO-101";
  $("robot").textContent=link?.online?
    "Live · "+link.mode+" · "+link.age_ms+" ms"+(link.xyz_mm?" · Z "+link.xyz_mm[2]+" mm":""):
    link?(link.status+" · "+link.reason+(link.retry_in_s?" Retrying in "+link.retry_in_s+"s":"")):"Checking feedback…";
  $("robot").classList.toggle("online",!!link?.online);
  $("taught").textContent=t.saved?"Pick, tip and return":t.poses.length?t.poses.length+" of 7 poses captured":"Record poses in Setup";
  const ids=Object.keys(s.tags).map(Number).filter(id=>id<6);
  const camerasReady=!!(s.camera&&stream&&lastUpload&&performance.now()-lastUpload<1750&&
    s.camera_source===(wrist?"wrist":"usb"));
  $("observe").disabled=!camerasReady;
  $("feedCount").textContent=[camerasReady?(wrist?"Wrist":"USB"):"",phoneOnline?"Phone":phoneReceived!==null?"Phone still":""].filter(Boolean).join(" + ")||"Waiting";
  const v=s.analysis.vessels;
  const issue=s.issue||v?.vinegar?.reason||v?.beaker?.reason;
  $("markers").textContent=!camerasReady?"Waiting for camera":s.calibrated?issue||"Reference matched":ids.length+"/6 detected · Fixed path only";
  $("tagList").textContent=s.calibrated?"Reference saved. "+(issue||""):"Detected IDs · "+(Object.keys(s.tags).join(", ")||"None");
  $("analysis").textContent=[s.analysis.level?.ok?s.analysis.level.ml.toFixed(2)+" mL":s.analysis.level?.reason,
    s.analysis.reaction?.ok?s.analysis.reaction.changed_pct+"% change":""].filter(Boolean).join(" · ");
  $("calibrate").disabled=!!wrist||!camerasReady||s.calibrated||ids.length!==6;
  if(wrist)$("markers").textContent="Wrist view · Manual placement check";
  $("camstate").classList.toggle("on",camerasReady);
  if(stream)$("camstate").textContent=camerasReady?(wrist?"LiveKit · "+wrist.name:"USB camera"):frameError||"Waiting for frames";
  $("authorize").hidden=s.connected||!t.saved;
  $("authorize").disabled=s.running||s.latched||!t.saved||!camerasReady||!!(s.calibrated&&issue)||!link?.online||!link.can_control||link.mode!=="holding";
  icon($("lock"),s.latched?"Stop latched":s.running?"In progress":link?.online&&link.mode==="disabled"?"Motors disabled":s.connected?"Listening":"Voice offline");
  $("guide").textContent=s.latched?"Inspect the physical arm and the last event.":s.running?"Supervise the full path. Say “Stop” if anything changes.":
    !link?.online?"Waiting for live feedback. Reconnection is automatic.":!link.can_control?"Read-only RUA assignment. Check your workspace role.":
    link.mode==="disabled"?"Check clearance, then select Connect & Enable in the RUA viewer. Wait for holding.":
    !s.connected?"Speak or type a request. Commands can move the arm immediately.":
    !camerasReady?"Camera required for motion.":link.mode!=="holding"?"Wait for a stationary, enabled arm.":
    "Astra chooses the route and distance. Say “Stop” to interrupt.";
  if(!s.connected&&voiceState==="connected"&&voice.ownsCall)void voice.close("Control connection closed.");
  if(!voice.peer&&s.connected)$("voiceStatus").textContent="Voice is running in another tab.";
  else if(!voice.peer&&!s.connected&&$("voiceStatus").textContent==="Voice is running in another tab.")
    $("voiceStatus").textContent="Speak a command and hear the result.";
  showTeaching(t);
  if(lastEvent!==s.entries[0]?.id){
    lastEvent=s.entries[0]?.id;
    const last=s.entries.find(e=>["fault","refused","stop","complete","viewer_result","live_error","start","motion","reset","tool"].includes(e.kind));
    $("commandResult").hidden=!last;
    if(last){
      $("commandResult").textContent=new Date(last.at).toLocaleTimeString("en-GB")+" · "+last.message;
      $("commandResult").classList.toggle("warn",["fault","stop","refused","live_error"].includes(last.kind));
    }
    $("events").replaceChildren(...rows(s.entries.slice(0,4)));
    if(page==="notebook")notebook().catch(e=>toast(e.message));
  }
}
let refreshing=false;
async function refresh(){
  if(refreshing)return;
  refreshing=true;
  try{state=await api("state");render(state);}
  catch(e){
    renderDryTrial(null);
    phoneOnline=false;phoneVisibility();
    $("robot").textContent="Console disconnected";
    $("robot").classList.remove("online");
    $("camstate").classList.remove("on");
    $("phase").classList.remove("on");
    $("phase").textContent="Unknown";
    $("stageXYZ").textContent="X —  Y —  Z —";
    $("jawValue").textContent="—";
    $("feedCount").textContent="Unknown";
    $("markers").textContent="No current status";
    $("guide").textContent="Controller unavailable. Check the arm in person.";
    icon($("lock"),"Connection lost");
    if(stream)$("camstate").textContent="Frame delivery unconfirmed";
    $("authorize").disabled=$("calibrate").disabled=$("observe").disabled=true;
    if(state?.running)toast("Lost controller contact. Check the physical cutoff.");
  }
  finally{refreshing=false;}
}
let armDisplay, sceneSession, nextScenePoll, sceneExpiry;
function paintArm(data, message){
  clearTimeout(sceneExpiry);
  armDisplay.update(data);
  $("sceneStatus").classList.toggle("on",!!data);
  $("sceneStatus").textContent=data?"Live pose":"No live pose";
  $("sceneMode").textContent=data?.mode||"Waiting";
  $("sceneMode").classList.toggle("on",!!data);
  $("sceneInfo").textContent=message;
  $("sceneAge").textContent=data?Math.round(data.age_ms)+" ms":"—";
  $("sceneGrip").textContent=data?(100*data.gripperOpening).toFixed(1)+"%":"—";
}
async function pollScene(signal){
  const started=performance.now();
  try{
    const response=await fetch("/api/scene",{
      cache:"no-store",headers:{"X-LabAgent":"1"},
      signal:AbortSignal.any([signal,AbortSignal.timeout(1500)]),
    });
    if(!response.ok)throw Error();
    const data=await response.json();
    if(signal.aborted)return;
    const age=data.age_ms;
    const remaining=750-age-(performance.now()-started);
    if(!data.online||!Number.isFinite(age)||age<0||remaining<=0){
      paintArm(null,data.reason||"Waiting for fresh feedback from the arm.");
    }else if(!data.arm||!Array.isArray(data.jointNames)||data.jointNames.length!==5||
      !Array.isArray(data.measuredJoints)||data.measuredJoints.length!==5||
      !data.measuredJoints.every(Number.isFinite)||!Number.isFinite(data.gripperOpening)){
      paintArm(null,"Waiting for all five joint angles and the gripper reading.");
    }else{
      paintArm(data,"Drag to orbit. Scroll or pinch to zoom.");
      // Expire the last pose even if the next request hangs or the server stops.
      sceneExpiry=setTimeout(()=>paintArm(null,"Feedback expired. Waiting for a new sample."),remaining);
    }
  }catch{
    if(!signal.aborted)paintArm(null,"Unable to read RUA feedback. Retrying automatically.");
  }
  if(!signal.aborted)nextScenePoll=setTimeout(()=>pollScene(signal),Math.max(0,200-(performance.now()-started)));
}
async function sceneVisibility(){
  sceneSession?.abort();
  clearTimeout(nextScenePoll);
  clearTimeout(sceneExpiry);
  if(page!=="bench"||document.hidden){
    if(armDisplay){
      paintArm(null,"Waiting for fresh feedback from the arm.");
    }
    return;
  }
  sceneSession=new AbortController();
  const {signal}=sceneSession;
  try{
    const {mount}=await import("/scene-assets/scene.js");
    if(signal.aborted)return;
    armDisplay??=mount($("armScene"));
    await pollScene(signal);
  }catch{
    if(signal.aborted)return;
    $("sceneStatus").textContent="3D unavailable";
    $("armScene").replaceChildren(element("p","Unable to open the RUA model. Check the scene build and reload."));
  }
}
document.addEventListener("visibilitychange",sceneVisibility);
function navigate(){
  if(location.hash==="#scene")history.replaceState(null,"","#bench");
  page=["notebook","setup"].includes(location.hash.slice(1))?location.hash.slice(1):"bench";
  document.title="LabAgent · "+({bench:"Bench",notebook:"Notebook",setup:"Setup"})[page];
  for(const link of document.querySelectorAll("nav a")){
    const active=link.hash==="#"+page;
    link.classList.toggle("active",active);$(link.hash.slice(1)).hidden=!active;
  }
  if(page==="notebook"){selected=null;notebook().catch(e=>toast(e.message));}
  moveVideo();
  void sceneVisibility();
  phoneVisibility();
  if(lastDecoded)lastDecoded=performance.now();
  if(page==="setup")chooseCamera().catch(e=>toast(e.message));
  window.scrollTo(0,0);
}
window.addEventListener("hashchange",navigate);
$("authorize").disabled=true;
navigate();refresh();setInterval(refresh,800);void watchRun();
if(new URLSearchParams(location.search).get("camera")==="wrist"){
  history.replaceState(null,"",location.pathname+location.hash);
  openCam().catch(e=>toast(e.message));
}
