"use strict";
const $ = (id) => document.getElementById(id);
const tables = JSON.parse($("texts").textContent);
const tg = window.Telegram && window.Telegram.WebApp;
const inTelegram = Boolean(tg && tg.initData);
const root = document.body, video = $("video"), image = $("image");
const user = (inTelegram && tg.initDataUnsafe.user) || {};
const asked = (inTelegram && tg.initDataUnsafe.start_param) || ""; // a language: opened from another bot's page
let texts = tables[asked] || tables[(user.language_code || "").slice(0, 2)] || tables.en;

const SHAPES = [["", 0], ["1:1", 1], ["4:5", 4 / 5], ["9:16", 9 / 16], ["16:9", 16 / 9]];
const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
const say = (key, values) => texts[key].replace(/\{(\w+)\}/g, (_, name) => values[name]);

let hello = null;    // what the bot allows
let file = null;     // the File chosen
let found = null;    // what the bot found in it, once it is uploaded
let seen = null;     // {kind, width, height, seconds}: what this device can show of it
let edit = null, target = null, quote = null, tool = "";
let sending = false, upload = null, round = 0, address = null, retry = null;

const fresh = () => ({ start: 0, end: seen && seen.seconds || 0, turn: 0, crop: null, shape: 0, speed: 1, mute: false });

// ---- what is said ----
function show(state, words, button) {
  root.dataset.state = state;
  $("says").textContent = words || "";
  $("retry").textContent = button || texts.retry;
  if (state !== "ready") { video.pause(); mainButton(""); }
}

async function ask(path, body) {
  let answer;
  try {
    answer = await fetch(path, {
      method: "POST", body: JSON.stringify(body || {}),
      headers: { "Content-Type": "application/json", Authorization: "tma " + (tg ? tg.initData : "") },
    });
  } catch {
    throw { words: texts.offline, status: 0 };
  }
  const data = await answer.json().catch(() => ({}));
  if (!answer.ok) throw { words: data.error || texts.failed, status: answer.status, data };
  return data;
}

function buzz(kind) {
  try {
    if (kind === "done") tg.HapticFeedback.notificationOccurred("success");
    else tg.HapticFeedback.selectionChanged();
  } catch { /* not in this app */ }
}
const megabytes = (bytes) => bytes >= 1048576 ? (bytes / 1048576).toFixed(bytes < 10485760 ? 1 : 0) + " MB"
  : Math.max(1, Math.round(bytes / 1024)) + " KB";
const clock = (at) => {
  const tenths = Math.round(at * 10), minutes = Math.floor(tenths / 600);
  return (minutes >= 60 ? Math.floor(minutes / 60) + ":" + String(minutes % 60).padStart(2, "0") : minutes) + ":" +
    String(Math.floor(tenths / 10) % 60).padStart(2, "0") + "." + tenths % 10;
};

// ---- the file: shown from the device while it is uploaded ----
const extension = (name) => (name.includes(".") ? name.split(".").pop() : "").toLowerCase();

function loaded(element, event) {
  return new Promise((resolve) => {
    const answer = (ok) => () => { clearTimeout(timer); resolve(ok); };
    const timer = setTimeout(answer(false), 8000);
    element.addEventListener(event, answer(true), { once: true });
    element.addEventListener("error", answer(false), { once: true });
  });
}

// What this device can play or show; anything else is a card with its name.
async function preview(chosen) {
  address = URL.createObjectURL(chosen);
  if (/^(video|audio)\//.test(chosen.type)) {
    const done = loaded(video, "loadedmetadata");
    video.src = address;
    video.load();
    if (await done && Number.isFinite(video.duration) && video.duration > 0) {
      return { kind: video.videoWidth ? "video" : "audio", width: video.videoWidth, height: video.videoHeight,
        seconds: video.duration };
    }
  } else if (chosen.type.startsWith("image/")) {
    const done = loaded(image, "load");
    image.src = address;
    if (await done && image.naturalWidth) {
      return { kind: "image", width: image.naturalWidth, height: image.naturalHeight, seconds: 0 };
    }
  }
  return { kind: "", width: 0, height: 0, seconds: 0 };
}

function forget() {
  round += 1;
  if (upload) upload.abort();
  if (address) URL.revokeObjectURL(address);
  upload = address = file = found = seen = edit = target = quote = retry = null;
  tool = "";
  video.removeAttribute("src");
  video.load();
  image.removeAttribute("src");
  $("file").value = "";
}

async function take(chosen) {
  forget();
  if (chosen.size > hello.limit * 1048576) return show("failed", say("too_large", { limit: hello.limit }), texts.another);
  file = chosen;
  const mine = round;
  show("loading", texts.loading);
  const looks = await preview(chosen);
  if (mine !== round) return;
  seen = looks;
  edit = fresh();
  video.hidden = seen.kind !== "video";
  image.hidden = seen.kind !== "image";
  root.classList.toggle("plain", seen.kind !== "video" && seen.kind !== "image");
  root.classList.toggle("moving", seen.kind === "video" || seen.kind === "audio");
  video.muted = seen.kind !== "audio";
  $("card-ext").textContent = (extension(chosen.name) || "?").toUpperCase();
  $("card-name").textContent = chosen.name;
  show("ready");
  drawTargets();
  open({ video: "trim", audio: "trim", image: "crop" }[seen.kind] || "");
  if (seen.kind === "video") { play(); drawStrip(mine); } else pause();
  send();
}

// A piece at a time; one that did not get through is sent again.
function send(key = "", at = 0, tries = 0) {
  const mine = round, request = upload = new XMLHttpRequest(), piece = file.slice(at, at + hello.piece);
  const last = at + piece.size >= file.size;
  found = null;
  request.open("POST", "/tools/file");
  request.timeout = 280000;
  request.setRequestHeader("Authorization", "tma " + tg.initData);
  request.setRequestHeader("Content-Type", "application/octet-stream");
  request.setRequestHeader("X-File-Name", encodeURIComponent(file.name.slice(-200)));
  request.setRequestHeader("X-File-Size", file.size);
  request.setRequestHeader("X-At", at);
  if (key) request.setRequestHeader("X-Upload", key);
  const tell = (sent) => {
    if (mine !== round) return;
    const percent = Math.floor((at + sent) / file.size * 100);
    busy(percent < 100 ? say("uploading", { percent }) : texts.reading);
  };
  request.upload.onprogress = (event) => tell(Math.min(event.loaded, piece.size));
  request.onload = () => {
    if (mine !== round) return;
    upload = null;
    let data = {};
    try { data = JSON.parse(request.responseText); } catch { /* said below */ }
    if (request.status !== 200) {
      return fail(data.error || texts.failed, !data.error || request.status >= 500 || request.status === 410);
    }
    if (!last) return send(data.upload, data.got);
    found = data;
    if (!found.kind) edit = fresh();
    // The first is the file's own format when it can be edited.
    if (!found.targets.some((one) => one.ext === target)) target = found.targets[0].ext;
    drawTargets();
    open(found.kind ? tool : "");
    changed();
  };
  request.onerror = request.ontimeout = () => {
    if (mine !== round) return;
    upload = null;
    if (tries === 3) return fail(texts.offline, true);
    setTimeout(() => { if (mine === round) send(key, at, tries + 1); }, 2000);
  };
  request.send(piece);
  tell(0);
}

// The same file once more, or another one.
function fail(words, again) {
  retry = again && file ? () => { show("ready"); if (seen.kind === "video") play(); send(); } : null;
  show("failed", words, retry ? texts.retry : texts.another);
}

// ---- the edit ----
const cut = () => edit.end - edit.start < (seen.seconds || 0) - 0.05;
function wanted() {
  const out = {};
  if (cut()) out.cut = [+edit.start.toFixed(2), +edit.end.toFixed(2)];
  if (edit.turn) out.turn = edit.turn;
  if (edit.crop) out.crop = edit.crop.map((part) => +part.toFixed(5));
  if (edit.speed !== 1) out.speed = edit.speed;
  if (edit.mute) out.mute = true;
  return out;
}
const edited = () => Object.keys(wanted()).length > 0;
const plays = () => (edit.end - edit.start) / edit.speed;

// Why this format can't be had now: "" when it can.
function refused(one) {
  if (edited() && !one.edits) return texts.whole_only;
  if (found.short_only.includes(one.ext) && (plays() || found.seconds) > found.short) {
    return say("too_long", { seconds: Math.round(found.short) });
  }
  return "";
}

let asking = 0;
function changed() {
  draw();
  if (!found || sending) return;
  drawTargets();
  quote = null;
  const one = found.targets.find((other) => other.ext === target);
  const why = one ? refused(one) : texts.pick;
  if (why || (target === found.own && !edited())) {
    clearTimeout(asking);
    $("line").textContent = why || texts.pick;
    return mainButton("");
  }
  mainButton(button(), false);
  clearTimeout(asking);
  asking = setTimeout(price, 250);
}

const button = () => (target === found.own ? texts.save : texts.convert) +
  (quote ? " · " + (quote.price ? quote.price + " ⚡" : texts.free) : "");

async function price() {
  const mine = round, body = { file: found.file, target, edit: wanted() }, key = JSON.stringify(body);
  try {
    const answer = await ask("/tools/quote", body);
    if (mine !== round || !found || key !== JSON.stringify({ file: found.file, target, edit: wanted() })) return;
    quote = answer;
    $("line").textContent = [say("sizes", { before: megabytes(found.size), after: megabytes(quote.size) }),
      ...found.notes].join(". ");
    mainButton(button(), true);
  } catch (problem) {
    if (mine !== round) return;
    if (problem.status === 410) return send();
    $("line").textContent = problem.words;
    if (!problem.status) asking = setTimeout(price, 3000);
  }
}

async function go() {
  if (!quote || sending) return;
  sending = true;
  mainButton(button(), false);
  if (inTelegram) tg.MainButton.showProgress(true);
  try {
    await ask("/tools/convert", { file: found.file, target, edit: wanted(), price: quote.price });
    buzz("done");
    if (!asked) return tg.close();
    // Opened from another bot's chat: the result is not where the page closes to.
    retry = () => { tg.openTelegramLink(hello.link); tg.close(); };
    show("sent", say("sent", { bot: hello.bot }), texts.open_chat);
  } catch (problem) {
    sending = false;
    if (problem.status === 410) return send();
    if (problem.status === 409 && problem.data.price !== undefined) quote = problem.data;
    if (problem.data && problem.data.write && tg.requestWriteAccess) {
      tg.requestWriteAccess((allowed) => { if (allowed) go(); });
    }
    $("line").textContent = problem.words;
    mainButton(button(), true);
  } finally {
    if (inTelegram) tg.MainButton.hideProgress();
  }
}

// ---- drawing ----
// The picture as large as it fits, turned as it will be.
function place() {
  const box = $("stage").getBoundingClientRect(), pad = 16;
  if (!seen || !seen.width || !box.width) return;
  const side = edit.turn % 2, width = side ? seen.height : seen.width, height = side ? seen.width : seen.height;
  const scale = Math.min((box.width - 2 * pad) / width, (box.height - 2 * pad) / height);
  const frame = $("frame").style, shown = (seen.kind === "video" ? video : image).style;
  frame.width = width * scale + "px";
  frame.height = height * scale + "px";
  frame.left = (box.width - width * scale) / 2 + "px";
  frame.top = (box.height - height * scale) / 2 + "px";
  shown.width = seen.width * scale + "px";
  shown.height = seen.height * scale + "px";
  shown.transform = `translate(-50%, -50%) rotate(${edit.turn * 90}deg)`;
  const [x, y, w, h] = edit.crop || [0, 0, 1, 1], crop = $("crop").style;
  crop.left = x * 100 + "%";
  crop.top = y * 100 + "%";
  crop.width = w * 100 + "%";
  crop.height = h * 100 + "%";
}

function draw() {
  if (!edit) return;
  place();
  root.classList.toggle("cropped", Boolean(edit.crop));
  const use = { trim: cut(), crop: edit.crop, turn: edit.turn, speed: edit.speed !== 1, sound: false };
  for (const tab of $("tabs").children) {
    tab.classList.toggle("used", Boolean(use[tab.dataset.tool]));
    tab.classList.toggle("open", tab.dataset.tool === tool);
    tab.setAttribute("aria-pressed", tab.dataset.tool === "sound" ? !edit.mute : tab.dataset.tool === tool);
  }
  tab("sound").classList.toggle("off", edit.mute);
  [...$("shapes").children].forEach((chip, at) => chip.classList.toggle("on", SHAPES[at][1] === edit.shape));
  [...$("speeds").children].forEach((chip, at) => chip.classList.toggle("on", hello.speeds[at] === edit.speed));
  if (!seen.seconds) return;
  const width = $("timeline").clientWidth, from = edit.start / seen.seconds * width, to = edit.end / seen.seconds * width;
  $("part").style.left = from + "px";
  $("part").style.width = to - from + "px";
  $("dim-left").style.width = from + "px";
  $("dim-right").style.width = width - to + "px";
  $("from").textContent = clock(edit.start);
  $("to").textContent = clock(edit.end);
  $("length").textContent = clock(plays());
}
const tab = (name) => $("tabs").querySelector(`[data-tool=${name}]`);

function drawTargets() {
  const row = $("targets");
  const list = found ? found.targets : [];
  if (row.children.length !== list.length || list.some((one, at) => row.children[at].dataset.ext !== one.ext)) {
    row.replaceChildren(...list.map((one) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.dataset.ext = one.ext;
      chip.textContent = one.label;
      chip.addEventListener("click", () => { if (!sending) { target = one.ext; buzz(); changed(); } });
      return chip;
    }));
  }
  list.forEach((one, at) => {
    row.children[at].classList.toggle("on", one.ext === target);
    row.children[at].classList.toggle("no", Boolean(refused(one)));
  });
  $("formats").hidden = !list.length;
}

// Frames of the clip along the strip, read on the device by a second player.
async function drawStrip(mine) {
  const canvas = $("strip"), dense = window.devicePixelRatio || 1;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  canvas.width = width * dense;
  canvas.height = height * dense;
  if (!width) return;
  const pen = canvas.getContext("2d"), reader = document.createElement("video"), count = Math.ceil(width / height);
  reader.muted = reader.playsInline = true;
  reader.preload = "auto";
  const ready = loaded(reader, "loadeddata");
  reader.src = address;
  if (!await ready) return;
  const side = Math.min(reader.videoWidth, reader.videoHeight);
  for (let at = 0; at < count && mine === round; at++) {
    const there = loaded(reader, "seeked");
    reader.currentTime = Math.min((at + 0.5) / count * seen.seconds, seen.seconds - 0.05);
    if (!await there || mine !== round) break;
    pen.drawImage(reader, (reader.videoWidth - side) / 2, (reader.videoHeight - side) / 2, side, side,
      at * height * dense, 0, height * dense, height * dense);
  }
  reader.removeAttribute("src");
  reader.load();
}

// ---- the tools ----
function open(name) {
  const kind = found ? found.kind && seen.kind : seen.kind;
  const has = { video: ["trim", "crop", "turn", "speed", "sound"], audio: ["trim", "speed"], image: ["crop", "turn"] }[kind] || [];
  for (const one of $("tabs").children) one.hidden = !has.includes(one.dataset.tool);
  $("tabs").hidden = !has.length;
  tool = has.includes(name) ? name : "";
  root.dataset.tool = tool;
  root.classList.toggle("cropping", tool === "crop");
  draw();
}

$("tabs").addEventListener("click", (event) => {
  const name = event.target.dataset.tool;
  if (!name || sending) return;
  buzz();
  if (name === "sound") {
    edit.mute = !edit.mute;
    changed();
  } else if (name === "turn") {
    edit.turn = (edit.turn + 1) % 4;
    if (edit.crop) edit.crop = [1 - edit.crop[1] - edit.crop[3], edit.crop[0], edit.crop[3], edit.crop[2]];
    if (edit.shape !== 1) edit.shape = 0;
    changed();
  } else open(name);
});

// ---- playing: the part goes round ----
let paused = true;
function play() {
  paused = false;
  root.classList.remove("paused");
  video.playbackRate = edit.speed;
  const started = video.play();
  if (started) started.catch(() => { if (!drag) pause(); });
}
function pause() {
  paused = true;
  root.classList.add("paused");
  video.pause();
}
let next = null;
function seek(at) {
  at = Math.min(at, seen.seconds - 0.05);
  if (video.seeking) { next = at; return; }
  next = null;
  video.currentTime = at;
}
video.addEventListener("seeked", () => { if (next !== null && seen) seek(next); });
$("play").addEventListener("click", () => { if (edit && !sending) (paused ? play : pause)(); });

function tick() {
  if (root.dataset.state === "ready" && seen && seen.seconds && !drag) {
    if (!video.seeking && (video.currentTime >= edit.end - 0.02 || video.currentTime < edit.start - 0.15 || video.ended)) {
      if (!paused || video.currentTime < edit.start - 0.15) seek(edit.start);
      if (!paused && video.paused) play();
    }
    $("head").style.left = clamp((video.currentTime - edit.start) / (edit.end - edit.start), 0, 1) * 100 + "%";
  }
  requestAnimationFrame(tick);
}

// ---- trimming and cropping by hand ----
let drag = null;
const least = () => Math.min(hello.shortest * 5, seen.seconds);

function setTime(kind, at) {
  if (kind === "start") edit.start = clamp(at, 0, edit.end - least());
  else if (kind === "end") edit.end = clamp(at, edit.start + least(), seen.seconds);
  else {
    const length = edit.end - edit.start;
    edit.start = clamp(at, 0, seen.seconds - length);
    edit.end = edit.start + length;
  }
  seek(kind === "end" ? edit.end : edit.start);
}

function hold(element, event, more) {
  if (drag || sending || !edit || event.button > 0) return;
  event.preventDefault();
  element.setPointerCapture(event.pointerId);
  drag = { id: event.pointerId, element, ...more };
  root.classList.add("holding");
}

$("timeline").addEventListener("pointerdown", (event) => {
  const box = $("timeline").getBoundingClientRect(), scale = seen.seconds / box.width;
  const at = (event.clientX - box.left) * scale;
  const kind = { "edge-start": "start", "edge-end": "end" }[event.target.id] || "part";
  if (kind === "part" && (at < edit.start || at > edit.end)) setTime(kind, at - (edit.end - edit.start) / 2);
  const off = (kind === "end" ? edit.end : edit.start) - at;
  hold($("timeline"), event, { was: paused, move: (x) => setTime(kind, (x - box.left) * scale + off) });
  video.pause();
  root.classList.remove("paused");
  draw();
});

$("crop").addEventListener("pointerdown", (event) => {
  const box = $("frame").getBoundingClientRect(), from = edit.crop || [0, 0, 1, 1];
  const corner = event.target.dataset.corner;
  const move = corner ? (x, y) => pull(corner, from, box, x, y) : (x, y) => {
    edit.crop = [clamp(from[0] + (x - event.clientX) / box.width, 0, 1 - from[2]),
      clamp(from[1] + (y - event.clientY) / box.height, 0, 1 - from[3]), from[2], from[3]];
  };
  hold($("crop"), event, { move });
});

// A corner follows the finger; the opposite one stays, and so does the shape chosen.
function pull(corner, from, box, x, y) {
  const west = corner.includes("w"), north = corner.includes("n");
  const stayX = (west ? from[0] + from[2] : from[0]) * box.width, stayY = (north ? from[1] + from[3] : from[1]) * box.height;
  const roomX = west ? stayX : box.width - stayX, roomY = north ? stayY : box.height - stayY, small = 40;
  let width = clamp((x - box.left - stayX) * (west ? -1 : 1), Math.min(small, roomX), roomX);
  let height = clamp((y - box.top - stayY) * (north ? -1 : 1), Math.min(small, roomY), roomY);
  if (edit.shape) {
    width = Math.min(Math.max(width, height * edit.shape), roomX, roomY * edit.shape);
    height = width / edit.shape;
  }
  edit.crop = [(west ? stayX - width : stayX) / box.width, (north ? stayY - height : stayY) / box.height,
    width / box.width, height / box.height];
}

window.addEventListener("pointermove", (event) => {
  if (!drag || event.pointerId !== drag.id) return;
  drag.move(event.clientX, event.clientY);
  draw();
});
function release(event) {
  if (!drag || event.pointerId !== drag.id) return;
  const { element, was } = drag;
  drag = null;
  root.classList.remove("holding");
  if (edit.crop && edit.crop[2] > 0.995 && edit.crop[3] > 0.995) edit.crop = null;
  if (element === $("timeline")) {
    seek(edit.start);
    (was ? pause : play)();
  }
  changed();
}
window.addEventListener("pointerup", release);
window.addEventListener("pointercancel", release);

$("times").addEventListener("click", (event) => {
  const step = event.target.dataset.step;
  if (!step || sending) return;
  const kind = step.slice(0, -1);
  setTime(kind, edit[kind] + (step.endsWith("+") ? 0.1 : -0.1));
  changed();
});

// The largest crop of a shape, in the middle.
function shape(ratio) {
  edit.shape = ratio;
  if (ratio) {
    const box = $("frame").getBoundingClientRect(), width = Math.min(box.width, box.height * ratio);
    const w = width / box.width, h = width / ratio / box.height;
    edit.crop = w > 0.995 && h > 0.995 ? null : [(1 - w) / 2, (1 - h) / 2, w, h];
  } else edit.crop = null;
  changed();
}

// ---- the button: Telegram's own at the bottom, or the page's where there is none ----
function mainButton(words, on) {
  const native = inTelegram && tg.MainButton && tg.platform !== "unknown";
  root.classList.toggle("own-button", !native && Boolean(words));
  $("go").textContent = words;
  $("go").disabled = !on;
  if (!native) return;
  if (!words) return tg.MainButton.hide();
  tg.MainButton.setParams({ text: words, is_visible: true, is_active: Boolean(on),
    color: on ? tg.themeParams.button_color : tg.themeParams.hint_color });
}
function busy(words) {
  if (root.dataset.state !== "ready") return;
  $("line").textContent = "";
  mainButton(words, false);
}

// ---- opening ----
function write() {
  document.documentElement.lang = Object.keys(tables).find((lang) => tables[lang] === texts);
  $("choose").textContent = texts.choose;
  $("save-as").textContent = texts.save_as;
  for (const one of $("tabs").children) one.textContent = texts[one.dataset.tool];
  $("play").setAttribute("aria-label", texts.play);
  $("another").setAttribute("aria-label", texts.another);
  for (const one of $("times").querySelectorAll("[data-step]")) {
    const [, kind, way] = one.dataset.step.match(/(\w+)(.)/);
    one.setAttribute("aria-label", texts[kind] + ": " + (way === "+" ? texts.later : texts.earlier));
  }
}
const chip = (words, act) => {
  const one = document.createElement("button");
  one.type = "button";
  one.textContent = words;
  one.addEventListener("click", () => { if (!sending) { buzz(); act(); } });
  return one;
};

async function begin() {
  show("loading", texts.loading);
  try {
    hello = await ask("/tools/hello");
  } catch (problem) {
    retry = begin;
    return show(problem.status === 401 ? "over" : "failed", problem.status === 401 ? texts.outside : problem.words);
  }
  texts = tables[hello.lang] || texts;
  write();
  $("about").textContent = say("about", { limit: hello.limit });
  $("shapes").replaceChildren(...SHAPES.map(([words, ratio]) => chip(words || texts.free_shape, () => shape(ratio))));
  $("speeds").replaceChildren(...hello.speeds.map((speed) => chip(speed + "×", () => {
    edit.speed = speed;
    if (!paused) play();
    changed();
  })));
  show("start");
}

$("choose").addEventListener("click", () => $("file").click());
$("another").addEventListener("click", () => { if (!sending) { forget(); show("start"); } });
$("retry").addEventListener("click", () => { if (retry) retry(); else { forget(); show("start"); } });
$("file").addEventListener("change", () => { if ($("file").files[0]) take($("file").files[0]); });
$("go").addEventListener("click", go);
window.addEventListener("resize", draw);
document.addEventListener("visibilitychange", () => {
  if (!seen || paused || drag || root.dataset.state !== "ready") return;
  if (document.hidden) video.pause(); else play();
});

write();
requestAnimationFrame(tick);
if (inTelegram) {
  tg.ready();
  tg.expand();
  try { tg.disableVerticalSwipes(); } catch { /* an older app */ }
  try { tg.setHeaderColor("secondary_bg_color"); } catch { /* an older app */ }
  tg.MainButton.onClick(go);
  begin();
} else show("over", texts.outside);
