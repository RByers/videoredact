"use strict";
// Review UI prototype. All coordinates in tracks are SOURCE pixels (post-rotation); scaled to display at render.
// Edit model: effective box(f) = base(f) + corr(f); corr is piecewise-linear over keyframes (hold beyond ends).
const $ = s => document.querySelector(s);
const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const CLS_COL = { face: "#ff5d5d", plate: "#ffd24a", person: "#5db7ff", text: "#9cff7a", manual: "#ff7be5" };
const col = o => CLS_COL[o.class] || "#ccc";
const q = new URLSearchParams(location.search);
const video = $("#v"), overlay = $("#overlay"), wrap = $("#wrap");
const app = window.app = { shownFrame: -1, stats: [], video };
let meta, doc, objs = [], F, N, frame = 0, mode = "review", sel = null, tool = null, dirty = false, drag = null, nextId = 1;
const els = new Map(); // id -> box element

// ---------- model ----------
function baseBox(o, f) {
  if (!o._fk) { o._fk = Object.keys(o.frames).map(Number).sort((a, b) => a - b); }
  const k = o._fk; if (!k.length) return [0, 0, 10, 10];
  if (o.frames[f]) return o.frames[f];
  // nearest recorded frame (hold at ends; for gaps, nearest)
  let lo = 0, hi = k.length - 1;
  if (f <= k[0]) return o.frames[k[0]]; if (f >= k[hi]) return o.frames[k[hi]];
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (k[m] <= f) lo = m; else hi = m; }
  return o.frames[f - k[lo] <= k[hi] - f ? k[lo] : k[hi]];
}
function keyList(o) { return o._ks || (o._ks = Object.keys(o.keys).map(Number).sort((a, b) => a - b)); }
function corr(o, f) {
  const k = keyList(o); if (!k.length) return [0, 0, 0, 0];
  if (f <= k[0]) return o.keys[k[0]]; if (f >= k[k.length - 1]) return o.keys[k[k.length - 1]];
  let lo = 0, hi = k.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (k[m] <= f) lo = m; else hi = m; }
  const a = o.keys[k[lo]], b = o.keys[k[hi]], t = (f - k[lo]) / (k[hi] - k[lo]);
  return a.map((v, i) => v + (b[i] - v) * t);
}
function boxAt(o, f) {
  const b = baseBox(o, f), c = corr(o, f);
  return [b[0] + c[0], b[1] + c[1], Math.max(4, b[2] + c[2]), Math.max(4, b[3] + c[3])];
}
const active = (o, f) => f >= o.span[0] && f <= o.span[1];
function setKey(o, f, box, single, pinned) {
  if (single && !pinned) for (const g of [f - 1, f + 1]) if (active(o, g) && !o.keys[g]) o.keys[g] = corr(o, g).slice();
  const b = baseBox(o, f); o.keys[f] = [box[0] - b[0], box[1] - b[1], box[2] - b[2], box[3] - b[3]];
  o._ks = null; dirty = true;
}

// ---------- frame <-> time ----------
const frameFromMedia = t => clamp(Math.round(t * F), 0, N - 1);       // rVFC mediaTime = n/F exactly for our CFR proxy
const frameFromTime = t => clamp(Math.floor(t * F + 1e-3), 0, N - 1); // fallback (currentTime, no rVFC)
app.frameFromMedia = frameFromMedia;
function seekFrame(n) { video.pause(); video.currentTime = (clamp(n, 0, N - 1) + 0.5) / F; } // aim mid-frame
app.seekFrame = seekFrame;

// ---------- boot ----------
(async function boot() {
  meta = await (await fetch("/api/meta")).json();
  doc = await (await fetch("/api/tracks")).json();
  F = meta.fps_num / meta.fps_den; N = meta.n_frames;
  objs = doc.objects; objs.forEach(o => { o.keys = o.keys || {}; const m = /^m(\d+)$/.exec(o.id); if (m) nextId = Math.max(nextId, +m[1] + 1); });
  Object.assign(app, { meta, objs, F, N, get frame() { return frame; }, boxAt, render, setMode });
  const cls = ["all", ...new Set(objs.map(o => o.class))];
  $("#clsFilter").innerHTML = cls.map(c => `<option>${c}</option>`).join("");
  buildTimeline(); buildList(); layout();
  new ResizeObserver(layout).observe($("#stage"));
  if (video.readyState < 1) await new Promise(r => video.addEventListener("loadedmetadata", r, { once: true }));
  startFrameLoop(); seekFrame(0);
  if (q.get("selftest")) { const s = document.createElement("script"); s.src = "/static/selftest.js"; document.body.appendChild(s); }
})();

function layout() {
  const st = $("#stage"), r = meta.proxy_w / meta.proxy_h;
  let w = st.clientWidth, h = w / r; if (h > st.clientHeight) { h = st.clientHeight; w = h * r; }
  wrap.style.width = w + "px"; wrap.style.height = h + "px"; render();
}
const scale = () => wrap.clientWidth / meta.src_w;

function startFrameLoop() {
  if ("requestVideoFrameCallback" in video) {
    const cb = (now, md) => { onFrame(frameFromMedia(md.mediaTime)); video.requestVideoFrameCallback(cb); };
    video.requestVideoFrameCallback(cb);
  } else { // fallback: poll currentTime each rAF
    const tick = () => { onFrame(frameFromTime(video.currentTime)); requestAnimationFrame(tick); }; tick();
  }
}
function onFrame(f) { frame = f; app.shownFrame = f; render(); updateHeader(); }

// ---------- overlay rendering ----------
function ensureEl(o) {
  let e = els.get(o.id); if (e) return e;
  e = document.createElement("div"); e.className = "box"; e.dataset.id = o.id; e.style.setProperty("--c", col(o));
  e.innerHTML = `<span class="lab"></span><i class="h nw" data-k="nw"></i><i class="h ne" data-k="ne"></i><i class="h sw" data-k="sw"></i><i class="h se" data-k="se"></i>`;
  e.addEventListener("pointerdown", ev => boxDown(ev, o));
  overlay.appendChild(e); els.set(o.id, e); return e;
}
function render() {
  if (!meta) return;
  const t0 = performance.now(), s = scale(), prev = mode === "preview";
  overlay.classList.toggle("preview", prev);
  for (const o of objs) {
    const e = els.get(o.id) || ensureEl(o);
    const show = active(o, frame) && (!prev || o.enabled);
    if (!show) { if (e._vis) { e.style.display = "none"; e._vis = false; } continue; }
    const b = boxAt(o, frame);
    if (!e._vis) { e.style.display = "block"; e._vis = true; }
    e.style.transform = `translate(${b[0] * s}px,${b[1] * s}px)`; e.style.left = e.style.top = "0";
    e.style.width = b[2] * s + "px"; e.style.height = b[3] * s + "px";
    e.classList.toggle("off", !o.enabled); e.classList.toggle("sel", o.id === sel);
    e.classList.toggle("blur", o.style.type === "blur");
    e.style.background = prev && o.style.type !== "blur" ? (o.style.color || "#000") : "";
    e.firstChild.textContent = `${o.label}${Object.keys(o.keys).length ? " *" : ""}`;
  }
  app.stats.push(performance.now() - t0); if (app.stats.length > 600) app.stats.shift();
}
function setMode(m) { mode = m; $("#bMode").textContent = "Mode: " + m; $("#bMode").classList.toggle("on", m === "preview"); render(); }

// ---------- box direct manipulation ----------
function boxDown(ev, o) {
  if (tool) return; ev.stopPropagation(); ev.preventDefault();
  if (mode === "preview") { toggle(o); return; }
  video.pause();
  const k = ev.target.dataset.k || "move";
  const pinned = ev.shiftKey; if (pinned) for (const g of [frame - 1, frame + 1]) if (active(o, g) && !o.keys[g]) o.keys[g] = corr(o, g).slice();
  o._ks = null;
  drag = { o, k, x: ev.clientX, y: ev.clientY, b: boxAt(o, frame), moved: false, single: ev.shiftKey, f: frame };
  try { ev.currentTarget.setPointerCapture(ev.pointerId); } catch (_) { }
  const mv = e => {
    const s = scale(), dx = (e.clientX - drag.x) / s, dy = (e.clientY - drag.y) / s;
    if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 3) return;
    drag.moved = true; let [x, y, w, h] = drag.b;
    if (k === "move") { x += dx; y += dy; }
    else { if (k.includes("w")) { x += dx; w -= dx; } if (k.includes("e")) w += dx; if (k.includes("n")) { y += dy; h -= dy; } if (k.includes("s")) h += dy; }
    setKey(o, drag.f, [x, y, w, h], drag.single, true); render(); refreshRow(o);
  };
  const up = () => {
    window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up);
    if (!drag.moved) { select(o.id); toggle(o); } else { select(o.id); buildList(); }
    drag = null;
  };
  window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
}
function toggle(o) { o.enabled = !o.enabled; dirty = true; render(); refreshRow(o); refreshItem(o); updateHeader(); }
function select(id) { sel = id; render(); document.querySelectorAll(".row,.it").forEach(r => r.classList.toggle("sel", r.dataset.id === id)); updateHeader(); }

// draw new box
$("#bDraw").onclick = () => setTool(tool ? null : "draw");
function setTool(t) { tool = t; overlay.classList.toggle("drawing", !!t); $("#bDraw").classList.toggle("on", !!t); }
overlay.addEventListener("pointerdown", ev => {
  if (tool !== "draw" || ev.target !== overlay) return;
  video.pause(); const r = overlay.getBoundingClientRect(), s = scale();
  const x0 = (ev.clientX - r.left) / s, y0 = (ev.clientY - r.top) / s, tmp = document.createElement("div");
  tmp.className = "box"; tmp.style.setProperty("--c", CLS_COL.manual); overlay.appendChild(tmp);
  const mv = e => { const x1 = (e.clientX - r.left) / s, y1 = (e.clientY - r.top) / s;
    tmp.style.cssText += `;left:${Math.min(x0, x1) * s}px;top:${Math.min(y0, y1) * s}px;width:${Math.abs(x1 - x0) * s}px;height:${Math.abs(y1 - y0) * s}px`; };
  const up = e => {
    window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); tmp.remove();
    const x1 = (e.clientX - r.left) / s, y1 = (e.clientY - r.top) / s, w = Math.abs(x1 - x0), h = Math.abs(y1 - y0);
    if (w > 8 && h > 8) addManual([Math.round(Math.min(x0, x1)), Math.round(Math.min(y0, y1)), Math.round(w), Math.round(h)]);
    setTool(null);
  };
  window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
});
function addManual(box) {
  const id = "m" + nextId++, f = frame;
  const o = { id, class: "manual", label: "manual " + id, enabled: true, style: { type: "solid", color: "#000000" },
    span: [f, Math.min(N - 1, f + 89)], frames: { [f]: box }, keys: {}, manual: true };
  try { // snapshot thumbnail from the current video frame
    const c = document.createElement("canvas"), k = meta.proxy_w / meta.src_w; c.width = 64; c.height = Math.max(8, Math.round(64 * box[3] / box[2]));
    c.getContext("2d").drawImage(video, box[0] * k, box[1] * k, box[2] * k, box[3] * k, 0, 0, c.width, c.height); o._thumb = c.toDataURL("image/jpeg", .7);
  } catch (e) { }
  objs.push(o); dirty = true; buildTimeline(); buildList(); select(id); render();
}

// ---------- timeline ----------
const rowsEl = $("#rows"), ruler = $("#ruler");
function buildTimeline() {
  rowsEl.innerHTML = "";
  for (const o of objs) {
    const r = document.createElement("div"); r.className = "row"; r.dataset.id = o.id; r.style.setProperty("--c", col(o));
    r.innerHTML = `<div class="nm"></div><div class="tr"><div class="bar"><i class="hd l"></i><i class="hd r"></i></div></div>`;
    r.querySelector(".nm").onclick = () => { select(o.id); toggle(o); };
    r.querySelector(".tr").addEventListener("pointerdown", e => { if (e.target.classList.contains("tr")) { select(o.id); scrubDown(e, r.querySelector(".tr")); } });
    for (const side of [0, 1]) r.querySelector(side ? ".hd.r" : ".hd.l").addEventListener("pointerdown", e => spanDown(e, o, side, r));
    rowsEl.appendChild(r); refreshRow(o);
  }
}
function refreshRow(o) {
  const r = rowsEl.querySelector(`[data-id="${o.id}"]`); if (!r) return;
  const nm = r.querySelector(".nm"); nm.textContent = o.label; nm.classList.toggle("off", !o.enabled);
  const bar = r.querySelector(".bar"), n1 = Math.max(1, N - 1);
  bar.style.left = o.span[0] / n1 * 100 + "%"; bar.style.width = Math.max(0.3, (o.span[1] - o.span[0]) / n1 * 100) + "%";
  bar.classList.toggle("off", !o.enabled);
  r.querySelectorAll(".kt").forEach(k => k.remove());
  for (const k of keyList(o)) { const t = document.createElement("i"); t.className = "kt"; t.style.left = k / n1 * 100 + "%"; r.querySelector(".tr").appendChild(t); }
}
function frameFromX(x, el) { const r = el.getBoundingClientRect(); return clamp(Math.round((x - r.left) / r.width * (N - 1)), 0, N - 1); }
function spanDown(ev, o, side, row) {
  ev.stopPropagation(); ev.preventDefault(); const tr = row.querySelector(".tr"); select(o.id); try { ev.target.setPointerCapture(ev.pointerId); } catch (_) { }
  const mv = e => { const f = frameFromX(e.clientX, tr); o.span[side] = side ? Math.max(f, o.span[0]) : Math.min(f, o.span[1]); dirty = true; refreshRow(o); render(); };
  const up = () => { window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); buildList(); };
  window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
}
function scrubDown(ev, el) {
  video.pause(); seekFrame(frameFromX(ev.clientX, el));
  const mv = e => seekFrame(frameFromX(e.clientX, el)), up = () => { window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); };
  window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
}
ruler.addEventListener("pointerdown", e => scrubDown(e, ruler));
function updateHeader() {
  const st = $("#status"), o = objs.find(o => o.id === sel);
  st.textContent = `frame ${frame}/${N - 1}  t=${(frame / F).toFixed(3)}s` + (o ? `  | ${o.label} ${o.enabled ? "REDACT" : "off"} span ${o.span[0]}-${o.span[1]} keys ${Object.keys(o.keys).length}` : "") + (dirty ? "  *unsaved" : "");
  $("#playhead").style.left = `calc(var(--lw) + (100% - var(--lw)) * ${frame / Math.max(1, N - 1)})`;
  $("#bPlay").textContent = video.paused ? "Play" : "Pause";
}
video.addEventListener("play", updateHeader); video.addEventListener("pause", updateHeader);

// ---------- sidebar ----------
function buildList() {
  const L = $("#list"); L.innerHTML = "";
  for (const o of objs) {
    const d = document.createElement("div"); d.className = "it" + (o.id === sel ? " sel" : ""); d.dataset.id = o.id;
    const src = o._thumb || `/api/thumb/${o.id}.jpg`;
    d.innerHTML = `<img loading="lazy" src="${src}" alt=""><div class="t"><b></b><div class="m"></div></div><input type="checkbox" title="redact">`;
    d.onclick = e => { select(o.id); if (active(o, frame) === false) seekFrame(o.span[0]); };
    d.querySelector("input").onclick = e => { e.stopPropagation(); toggle(o); };
    L.appendChild(d); refreshItem(o);
  }
}
function refreshItem(o) {
  const d = $(`.it[data-id="${o.id}"]`); if (!d) return;
  d.querySelector("b").textContent = o.label; d.querySelector("input").checked = o.enabled;
  d.querySelector(".m").textContent = `${o.class} · ${o.style.type} · ${o.span[0]}–${o.span[1]} · ${Object.keys(o.keys).length} keys`;
}
function bulk(fn) { const c = $("#clsFilter").value; objs.filter(o => c === "all" || o.class === c).forEach(o => { fn(o); refreshRow(o); refreshItem(o); }); dirty = true; render(); updateHeader(); }
$("#bOn").onclick = () => bulk(o => o.enabled = true);
$("#bOff").onclick = () => bulk(o => o.enabled = false);
$("#bStyle").onclick = () => bulk(o => o.style = { ...o.style, type: $("#styleSel").value });

// ---------- controls & keyboard ----------
$("#bPlay").onclick = togglePlay; $("#bPrev").onclick = () => seekFrame(frame - 1); $("#bNext").onclick = () => seekFrame(frame + 1);
$("#bMode").onclick = () => setMode(mode === "review" ? "preview" : "review");
$("#bSave").onclick = save;
function togglePlay() { video.paused ? video.play() : video.pause(); }
async function save() {
  const body = JSON.stringify(doc, (k, v) => k[0] === "_" ? undefined : v);
  const r = await fetch("/api/tracks", { method: "PUT", headers: { "content-type": "application/json" }, body });
  if (r.ok) { dirty = false; updateHeader(); }
}
function jump(dir) { // next/prev "interesting" frame of selected object: span ends and keyframes
  const o = objs.find(o => o.id === sel); if (!o) return;
  const pts = [...new Set([o.span[0], o.span[1], ...keyList(o)])].sort((a, b) => a - b);
  const t = dir > 0 ? pts.find(p => p > frame) : [...pts].reverse().find(p => p < frame); if (t !== undefined) seekFrame(t);
}
document.addEventListener("keydown", e => {
  if (e.target.tagName === "SELECT") return;
  const o = objs.find(o => o.id === sel), meta_ = e.metaKey || e.ctrlKey; let h = true;
  if (meta_ && e.key === "s") save();
  else if (e.key === "ArrowLeft") seekFrame(frame - (e.shiftKey ? 10 : 1));
  else if (e.key === "ArrowRight") seekFrame(frame + (e.shiftKey ? 10 : 1));
  else if (e.key === " ") togglePlay();
  else if (e.key === "p") setMode(mode === "review" ? "preview" : "review");
  else if (e.key === "n") setTool(tool ? null : "draw");
  else if (e.key === "d" && o) toggle(o);
  else if (e.key === "Tab") { const i = objs.findIndex(x => x.id === sel); const n = objs[(i + (e.shiftKey ? objs.length - 1 : 1)) % objs.length]; if (n) { select(n.id); if (!active(n, frame)) seekFrame(n.span[0]); } }
  else if ((e.key === "[" || e.key === "]") && o) { o.span[e.key === "[" ? 0 : 1] = frame; if (o.span[0] > o.span[1]) o.span[e.key === "[" ? 1 : 0] = frame; dirty = true; refreshRow(o); refreshItem(o); render(); updateHeader(); }
  else if (e.key === "." ) jump(1); else if (e.key === ",") jump(-1);
  else if (e.key === "Backspace" && o) { if (o.manual) { objs.splice(objs.indexOf(o), 1); els.get(o.id)?.remove(); els.delete(o.id); sel = null; buildTimeline(); buildList(); } else { o.keys = {}; o._ks = null; refreshRow(o); refreshItem(o); } dirty = true; render(); updateHeader(); }
  else if (e.key === "Escape") setTool(null);
  else h = false;
  if (h) e.preventDefault();
});
window.addEventListener("beforeunload", e => { if (dirty) e.preventDefault(); });
