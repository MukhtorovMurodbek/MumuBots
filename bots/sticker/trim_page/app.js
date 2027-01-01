"use strict";
const $ = (id) => document.getElementById(id);
const texts = JSON.parse($("texts").textContent);
const tg = window.Telegram && window.Telegram.WebApp;
const inTelegram = Boolean(tg && tg.initData);
const token = new URLSearchParams(location.search).get("clip") || "";
const video = $("video"), root = document.body;

const VIEW_SECONDS = 15; // the most the strip shows at once
const SNAP_PIXELS = 7;
let clip = null, strip = null;
let start = 0, end = 0, left = 0; // seconds; left: where the strip begins
let drag = null, sending = false, wanted = null, wasSnapped = false;

// ---- what is said ----
function say(state, words) {
  root.dataset.state = state;
  $("says").textContent = words || "";
  if (state !== "ready") mainButton(false);
}

async function ask(path, body) {
  let answer;
  try {
    answer = await fetch(path, {
      method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", Authorization: "tma " + (tg ? tg.initData : "") },
    });
  } catch {
    throw { words: texts.offline, again: true };
  }
  const data = await answer.json().catch(() => ({}));
  if (!answer.ok) throw { words: data.error || texts.failed, again: answer.status >= 500 };
  return data;
}

function buzz(kind) {
  try {
    if (kind === "done") tg.HapticFeedback.notificationOccurred("success");
    else tg.HapticFeedback.selectionChanged();
  } catch { /* not in this app */ }
}

// ---- the choice ----
const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
const longest = () => Math.min(clip.limit * clip.speed, clip.duration);
const least = () => Math.min(clip.least, clip.duration);
const view = () => Math.min(VIEW_SECONDS, clip.duration);
const width = () => $("timeline").clientWidth;
const speedNow = () => {
  const length = end - start;
  if (length <= clip.limit + 0.05) return 1;
  return Math.min(clip.speed, Math.max(1.1, Math.ceil(+(length / clip.limit * 10).toFixed(6)) / 10));
};
const clock = (at) => {
  const tenths = Math.round(at * 10);
  return Math.floor(tenths / 600) + ":" + String(Math.floor(tenths / 10) % 60).padStart(2, "0") + "." + tenths % 10;
};

// An edge near the longest sticker at normal speed settles on it.
function snapped(length) {
  const near = Math.abs(length - clip.limit) < SNAP_PIXELS * view() / width();
  if (near && !wasSnapped) buzz();
  wasSnapped = near;
  return near ? clip.limit : length;
}

function setStart(at) {
  at = clamp(at, Math.max(0, end - longest()), end - least());
  start = Math.max(0, end - snapped(end - at));
}
function setEnd(at) {
  at = clamp(at, start + least(), Math.min(clip.duration, start + longest()));
  end = Math.min(clip.duration, start + snapped(at - start));
}
function move(at) {
  const length = end - start;
  start = clamp(at, 0, clip.duration - length);
  end = start + length;
}
function show(from, to) {
  if (from < left || to > left + view()) left = (from + to - view()) / 2;
  left = clamp(left, 0, clip.duration - view());
}

// ---- drawing ----
function drawStrip() {
  const canvas = $("strip"), w = width(), h = canvas.clientHeight, dense = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dense)) { canvas.width = w * dense; canvas.height = h * dense; }
  const pen = canvas.getContext("2d"), scale = w / view();
  pen.setTransform(dense, 0, 0, dense, 0, 0);
  pen.clearRect(0, 0, w, h);
  if (!strip) return;
  for (let slot = Math.floor(left * scale / h); slot * h < left * scale + w; slot++) {
    const middle = (slot + 0.5) * h / scale;
    const tile = clamp(Math.floor(middle / clip.duration * clip.tiles), 0, clip.tiles - 1);
    pen.drawImage(strip, tile % clip.across * clip.side, Math.floor(tile / clip.across) * clip.side, clip.side, clip.side,
      slot * h - left * scale, 0, h, h);
  }
}

function draw() {
  const w = width(), scale = w / view(), from = (start - left) * scale, to = (end - left) * scale, speed = speedNow();
  drawStrip();
  $("part").style.transform = `translateX(${from}px)`;
  $("part").style.width = to - from + "px";
  $("dim-left").style.width = clamp(from, 0, w) + "px";
  $("dim-right").style.width = clamp(w - to, 0, w) + "px";
  root.classList.toggle("fast", speed > 1);
  $("from").textContent = clock(start);
  $("to").textContent = clock(end);
  $("length").textContent = (end - start).toFixed(1) + " " + texts.seconds + (speed > 1 ? ", " + speed + "×" : "");
  $("whole-part").style.width = (end - start) / clip.duration * 100 + "%";
  $("whole-part").style.left = `min(${start / clip.duration * 100}%, 100% - 14px)`;
  for (const [id, at] of [["edge-start", start], ["edge-end", end], ["part", start]]) {
    $(id).setAttribute("aria-valuemin", 0);
    $(id).setAttribute("aria-valuemax", clip.duration.toFixed(1));
    $(id).setAttribute("aria-valuenow", at.toFixed(1));
    $(id).setAttribute("aria-valuetext", clock(at));
  }
}

// ---- playing: the part goes round, as the sticker will ----
let paused = false;
function play() {
  paused = false;
  root.classList.remove("paused");
  video.playbackRate = speedNow();
  const started = video.play();
  if (started) started.catch(() => { if (!drag) pause(); });
}
function pause() {
  paused = true;
  root.classList.add("paused");
  video.pause();
}
// One seek at a time: the newest wish waits for the one running.
function seek(at) {
  at = Math.min(at, clip.duration - 0.05);
  if (video.seeking) { wanted = at; return; }
  wanted = null;
  video.currentTime = at;
}
video.addEventListener("seeked", () => { if (wanted !== null) seek(wanted); });

let last = 0;
function tick(now) {
  const passed = Math.min(0.1, (now - last) / 1000);
  last = now;
  if (clip && root.dataset.state === "ready") {
    if (drag) scrollAtEdge(passed);
    else if (!video.seeking && (video.currentTime >= end - 0.02 || video.currentTime < start - 0.15 || video.ended)) {
      seek(start);
      if (!paused && video.paused) play();
    }
    const along = clamp((video.currentTime - start) / (end - start), 0, 1);
    $("head").style.left = along * 100 + "%";
  }
  requestAnimationFrame(tick);
}

// ---- dragging ----
const timeAt = (x) => left + (x - $("timeline").getBoundingClientRect().left) * view() / width();

function follow() {
  const at = timeAt(drag.x);
  if (drag.kind === "start") setStart(at + drag.off);
  else if (drag.kind === "end") setEnd(at + drag.off);
  else move(at + drag.off);
  seek(drag.kind === "end" ? end : start);
  draw();
}

// Held near the strip's end, it runs on under the finger.
function scrollAtEdge(passed) {
  if (drag.kind === "whole") return;
  const box = $("timeline").getBoundingClientRect(), zone = 24;
  const push = drag.x < box.left + zone ? drag.x - box.left - zone : Math.max(0, drag.x - box.right + zone);
  const next = clamp(left + clamp(push / zone, -1.5, 1.5) * view() * 0.5 * passed, 0, clip.duration - view());
  if (push && drag.moved && next !== left) { left = next; follow(); }
}

function grab(event) {
  if (!clip || drag || sending || event.button > 0) return;
  event.preventDefault();
  const at = timeAt(event.clientX), kind = { "edge-start": "start", "edge-end": "end" }[event.target.id] || "part";
  if (kind === "part" && (at < start || at > end)) move(at - (end - start) / 2);
  drag = { kind, x: event.clientX, from: event.clientX, moved: false, id: event.pointerId,
    off: (kind === "end" ? end : start) - at };
  hold($("timeline"), event);
  follow();
}
function grabWhole(event) {
  if (!clip || drag || sending || event.button > 0) return;
  event.preventDefault();
  drag = { kind: "whole", id: event.pointerId };
  hold($("whole"), event);
  followWhole(event.clientX);
}
function followWhole(x) {
  const box = $("whole").getBoundingClientRect();
  move((x - box.left) / box.width * clip.duration - (end - start) / 2);
  left = clamp((start + end - view()) / 2, 0, clip.duration - view());
  seek(start);
  draw();
}
function hold(element, event) {
  element.setPointerCapture(event.pointerId);
  root.classList.add("holding");
  root.classList.remove("paused");
  video.pause();
}
function drags(event) {
  if (!drag || event.pointerId !== drag.id) return;
  if (drag.kind === "whole") return followWhole(event.clientX);
  drag.x = event.clientX;
  drag.moved = drag.moved || Math.abs(drag.x - drag.from) > 4;
  follow();
}
function release(event) {
  if (!drag || event.pointerId !== drag.id) return;
  drag = null;
  root.classList.remove("holding");
  show(start, end);
  draw();
  seek(start);
  play();
}
$("timeline").addEventListener("pointerdown", grab);
$("whole").addEventListener("pointerdown", grabWhole);
for (const element of [$("timeline"), $("whole")]) {
  element.addEventListener("pointermove", drags);
  element.addEventListener("pointerup", release);
  element.addEventListener("pointercancel", release);
}

$("part").addEventListener("keydown", (event) => {
  const way = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
  if (!way || !clip || sending) return;
  event.preventDefault();
  const by = way * (event.shiftKey ? 1 : 0.1);
  if (event.target.id === "edge-start") start = clamp(start + by, Math.max(0, end - longest()), end - least());
  else if (event.target.id === "edge-end") {
    end = clamp(end + by, start + least(), Math.min(clip.duration, start + longest()));
  } else move(start + by);
  show(start, end);
  draw();
  seek(start);
  play();
});
$("play").addEventListener("click", () => { if (clip && !sending) (paused ? play : pause)(); });

// ---- the button: Telegram's own at the bottom, or the page's where there is none ----
function mainButton(on) {
  const native = inTelegram && tg.MainButton && tg.platform !== "unknown";
  root.classList.toggle("own-button", !native);
  $("make").disabled = !on;
  if (!native) return;
  tg.MainButton.setText(texts.make);
  if (on) tg.MainButton.show().enable();
  else if (sending) tg.MainButton.disable();
  else tg.MainButton.hide();
}

async function make() {
  if (!clip || sending) return;
  sending = true;
  mainButton(false);
  if (inTelegram) tg.MainButton.showProgress(true);
  try {
    await ask("/trim/make", { clip: token, start: +start.toFixed(2), end: +end.toFixed(2) });
    buzz("done");
    tg.close();
  } catch (problem) {
    sending = false;
    video.pause();
    retry = problem.again ? () => { say("ready"); mainButton(true); play(); } : null;
    say(problem.again ? "failed" : "over", problem.words || texts.failed);
  } finally {
    if (inTelegram) tg.MainButton.hideProgress();
  }
}
$("make").addEventListener("click", make);

// ConvertBot's page, over this one.
$("advanced").addEventListener("click", () => {
  if (clip) pause();
  tg.openTelegramLink(texts.advanced_link);
});

// ---- opening ----
let retry = null;
$("retry").addEventListener("click", () => (retry || open)());

function loaded(element, event) {
  return new Promise((resolve, reject) => {
    element.addEventListener(event, resolve, { once: true });
    element.addEventListener("error", () => reject({ words: texts.failed, again: true }), { once: true });
  });
}

async function open() {
  retry = null;
  clip = null;
  say("loading", texts.loading);
  try {
    const found = await ask("/trim/open", { clip: token });
    const picture = new Image();
    const both = Promise.all([loaded(picture, "load"), loaded(video, "loadedmetadata")]);
    picture.src = found.strip;
    video.src = found.video;
    video.load();
    await both;
    clip = found;
    strip = picture;
    if (Number.isFinite(video.duration)) clip.duration = Math.min(clip.duration, video.duration);
    [start, end] = found.cut || [0, Math.min(clip.limit, clip.duration)];
    end = Math.min(end, clip.duration);
    root.classList.toggle("long", clip.duration > VIEW_SECONDS);
    say("ready");
    show(start, end);
    draw();
    mainButton(true);
    seek(start);
    play();
  } catch (problem) {
    say(problem.again ? "failed" : "over", problem.words || texts.failed);
  }
}

// The clip is let go after a while on the server: fetched anew.
video.addEventListener("error", () => { if (clip && !sending) open(); });
document.addEventListener("visibilitychange", () => {
  if (!clip || paused || drag) return;
  if (document.hidden) video.pause(); else play();
});
window.addEventListener("resize", () => { if (clip) draw(); });

$("hint").textContent = texts.hint;
$("make").textContent = texts.make;
$("advanced").textContent = texts.advanced;
$("advanced").hidden = !texts.advanced_link;
$("retry").textContent = texts.retry;
$("play").setAttribute("aria-label", texts.play);
$("edge-start").setAttribute("aria-label", texts.start);
$("edge-end").setAttribute("aria-label", texts.end);
$("part").setAttribute("aria-label", texts.part);
if (inTelegram) {
  tg.ready();
  tg.expand();
  try { tg.disableVerticalSwipes(); } catch { /* an older app */ }
  try { tg.setHeaderColor("secondary_bg_color"); } catch { /* an older app */ }
  tg.MainButton.onClick(make);
}
mainButton(false);
requestAnimationFrame(tick);
if (inTelegram) open();
else say("over", texts.outside);
