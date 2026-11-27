// Review screen: proxy video with frame-accurate overlay, preview / exact modes, drag-resize boxes, new-region tool,
// transport and keyboard flow. Timeline and side panels live in timeline.js / panels.js; edits in edits.js.
import { api, subscribe } from "./api.js";
import { $, h, clear, clamp, toast, fmtTC, contextMenu } from "./util.js";
import { S, emit, on, resetState, setPlan, objById, primary, selected, curRaw, curMat, col, nextKey, keyAt, filterOn, passesFilter } from "./state.js";
import { motionContext, spanOf } from "./materialize.js";
import * as E from "./edits.js";
import { buildTimeline } from "./timeline.js";
import { clampZoom, stepZoom, wheelFactor, anchorScroll, revealScroll } from "./zoom.js";
import { openTriage } from "./triage.js";
import { buildSide, gotoItem, stepItem, acceptItem, ensureCandidates, jumpCandidate, loadVerify, redactItemBox } from "./panels.js";

const dpr = () => window.devicePixelRatio || 1;

export async function mount(root, { args }) {
  const jid = args[0];
  resetState(jid);
  const info = await api.job(jid).catch(e => { root.append(h("div", { class: "panel err" }, "Job not found: " + e.message)); return null; });
  if (!info) return;
  S.job = info.summary; S.index = info.index; S.threshold = info.job.settings.threshold;
  if (!S.index || !["done", "stale"].includes(S.job.stages.plan.state)) {
    root.append(h("div", { class: "page narrow" }, h("h1", {}, S.job.label), h("p", {}, "This job is not ready for review yet (status: " + S.job.status + ")."), h("a", { class: "btn", href: "#/queue" }, "Back to queue")));
    return;
  }
  const ix = S.index;
  S.F = ix.proxy.fps[0] / ix.proxy.fps[1]; S.N = ix.n_frames; S.W = ix.width; S.H = ix.height;
  const [planR, items, motion, ver] = await Promise.all([api.planH(jid), api.review(jid).catch(() => ({ items: [] })),
    api.motion(jid).catch(() => null), api.verify(jid).catch(() => null)]);
  S.items = items.items;
  S.motion = motion; S.ctx = motionContext(motion); S.hasMotion = !!(S.ctx && S.ctx.hasScene);
  if (ver) { S.verify = ver.data; S.verifyCurrent = ver.headers.get("X-Verify-Current") === "1"; }
  const plan = planR.data;
  S.canUndo = planR.headers.get("X-Can-Undo") === "1"; S.canRedo = planR.headers.get("X-Can-Redo") === "1";
  setPlan(plan);
  api.prefetchThumbs(jid).catch(() => {});     // start the server's thumbnail sweep while the user looks around
  S.brushFollow = "none";
  root.classList.add("fullscreen");

  // ------------------------------------------------------------------ DOM
  const video = h("video", { src: api.proxyUrl(jid), playsinline: "", muted: true, preload: "auto", disablepictureinpicture: "" });
  video.muted = true;
  const pv = h("canvas", { class: "pv" });
  const exact = h("img", { class: "exact", alt: "" });
  const overlay = h("div", { class: "overlay" });
  const wrap = h("div", { class: "wrap" }, video, pv, exact, overlay);
  const vport = h("div", { class: "vport" }, wrap);  // scrolls when zoomed in
  const stage = h("div", { class: "stage" }, vport, h("div", { class: "modebadge", id: "modebadge" }));
  const tpl = h("div", { class: "timeline" });
  const side = h("aside", { class: "rside" });
  const top = h("div", { class: "rtop" });
  const transport = h("div", { class: "transport" });
  root.append(h("div", { class: "review" }, top, h("div", { class: "rmain" }, h("div", { class: "rleft" }, stage, transport, tpl), side)));

  // ------------------------------------------------------------------ top bar + transport
  const bUndo = h("button", { title: "Undo (Z)", onclick: () => E.undo() }, "Undo");
  const bRedo = h("button", { title: "Redo (Shift+Z)", onclick: () => E.redo() }, "Redo");
  const revEl = h("span", { class: "dim" });
  const statusEl = h("span", { class: "badge" });
  const busyEl = h("span", { class: "dim busy" });
  top.append(h("a", { href: "#/queue", class: "btn" }, "< Queue"), h("b", { class: "jt" }, S.job.label), statusEl, revEl, busyEl, h("span", { class: "grow" }),
    bUndo, bRedo, h("button", { onclick: () => helpToggle(), title: "Keyboard shortcuts (?)" }, "?"));
  const updTop = () => { revEl.textContent = `plan rev ${S.rev}`; statusEl.textContent = S.job.status; statusEl.className = "badge s-" + S.job.status; busyEl.textContent = S.busy ? "saving..." : ""; };
  const updHist = () => { bUndo.disabled = !S.canUndo || S.busy > 0; bRedo.disabled = !S.canRedo || S.busy > 0; };
  on("plan", () => { updTop(); updHist(); }); on("busy", () => { updTop(); updHist(); }); on("job", updTop); on("edited", updHist); updTop(); updHist();

  const frameIn = h("input", { type: "number", min: 0, max: S.N - 1, value: 0, class: "num frm", title: "Jump to frame", onchange: e => seekFrame(+e.target.value) });
  const tcEl = h("span", { class: "tc dim" });
  const bPlay = h("button", { class: "play", onclick: () => togglePlay(), title: "Space" }, "Play");
  const speed = h("select", { title: "Playback speed (scan faster)", onchange: e => { video.playbackRate = +e.target.value; } }, [0.25, 0.5, 1, 2, 4, 8].map(v => h("option", { value: v, selected: v === 1 }, v + "x")));
  const modeBtns = {};
  const mkMode = (m, label, tip) => (modeBtns[m] = h("button", { class: "tog", title: tip, onclick: () => setMode(S.mode === m ? "outline" : m) }, label));
  const bBrush = h("button", { class: "tog", title: "New region (B): drag a box on the video to add a redaction region", onclick: () => setTool(S.tool === "brush" ? null : "brush") }, "New region");
  const brushFollow = h("select", { title: "How the next new region moves", onchange: e => { S.brushFollow = e.target.value; } },
    h("option", { value: "none" }, "static / keyframes"), S.hasMotion ? h("option", { value: "scene" }, "follow scene") : null, h("option", { value: "object" }, "follow object (track)"));
  const cbDil = h("input", { type: "checkbox", checked: true, onchange: e => { S.layers.dilated = e.target.checked; emit("view"); } });
  const cbCand = h("input", { type: "checkbox", disabled: false, onchange: async e => { S.layers.cand = e.target.checked; if (S.layers.cand) { await ensureCandidates(); } emit("view"); } });
  const bZOut = h("button", { title: "Zoom out (-)", onclick: () => setZoom(stepZoom(Z, -1)) }, "−");
  const bZFit = h("button", { class: "zlbl", title: "Zoom to fit (0). Ctrl/⌘+scroll or pinch zooms at the pointer; drag empty video to pan", onclick: () => setZoom(1) }, "100%");
  const bZIn = h("button", { title: "Zoom in (+)", onclick: () => setZoom(stepZoom(Z, 1)) }, "+");
  const bSound = h("button", { class: "tog", title: "Proxy audio is unredacted: muted by default", onclick: () => { video.muted = !video.muted; bSound.classList.toggle("on", !video.muted); } }, "Sound");
  transport.append(
    h("button", { onclick: () => seekFrame(0), title: "Home" }, "|<"), h("button", { onclick: () => seekFrame(S.frame - 10), title: "Shift+Left" }, "-10"),
    h("button", { onclick: () => seekFrame(S.frame - 1), title: "Left" }, "-1"), bPlay, h("button", { onclick: () => seekFrame(S.frame + 1), title: "Right" }, "+1"),
    h("button", { onclick: () => seekFrame(S.frame + 10), title: "Shift+Right" }, "+10"), h("button", { onclick: () => seekFrame(S.N - 1), title: "End" }, ">|"),
    frameIn, h("span", { class: "dim" }, "/ " + (S.N - 1)), tcEl, speed,
    h("span", { class: "zoomctl" }, bZOut, bZFit, bZIn),
    h("span", { class: "sep" }),
    mkMode("preview", "Preview", "Show the redaction as it will render (P), approximated on a canvas"),
    mkMode("exact", "Exact", "Exact server-rendered frame (E)"),
    h("label", { class: "chk inline", title: "Show the dilated redaction area" }, cbDil, "areas"),
    h("label", { class: "chk inline", title: "Possible faces (below the apply threshold or too brief) that are not covered (L)" }, cbCand, "possible faces"),
    h("span", { class: "sep" }), bBrush, brushFollow, bSound);

  // ------------------------------------------------------------------ frame mapping (CONTRACTS 4)
  const frameFromMedia = t => clamp(Math.round(t * S.F), 0, S.N - 1);   // rVFC mediaTime = n / fps exactly
  const frameFromTime = t => clamp(Math.floor(t * S.F + 1e-3), 0, S.N - 1);
  let rvfcSeen = 0;
  function seekFrame(n) {
    n = clamp(Math.round(n) || 0, 0, S.N - 1);
    video.pause();
    S.frame = n;
    video.currentTime = (n + 0.5) / S.F;           // ALWAYS the frame middle: n/F lands on n-1 in 32-68 % of seeks
    onFrame(n, true);
  }
  function onFrame(n, soft) { S.frame = n; emit("frame", { soft }); }
  if ("requestVideoFrameCallback" in video) {
    const cb = (now, md) => { if (!video.seeking) { rvfcSeen++; const n = frameFromMedia(md.mediaTime); if (n !== S.frame) onFrame(n); else drawPreview(); } video.requestVideoFrameCallback(cb); };
    video.requestVideoFrameCallback(cb);
  } else {
    const tick = () => { const n = frameFromTime(video.currentTime); if (n !== S.frame && !video.seeking) onFrame(n); requestAnimationFrame(tick); };
    tick();
  }
  video.addEventListener("seeked", () => { // fallback when rVFC is unavailable or throttled (hidden tab)
    setTimeout(() => { if (!rvfcSeen || video.paused) { const n = frameFromTime(video.currentTime); if (n !== S.frame) onFrame(n); else { drawPreview(); } } }, 60);
  });
  video.addEventListener("play", () => { bPlay.textContent = "Pause"; if (S.mode === "exact") setMode("outline"); renderOverlay(); });
  video.addEventListener("pause", () => { bPlay.textContent = "Play"; scheduleExact(); renderOverlay(); });
  function togglePlay() { if (S.rendered) { video.paused ? video.play() : video.pause(); return; } video.paused ? video.play() : video.pause(); }
  const updFrameUI = () => {
    frameIn.value = S.frame; tcEl.textContent = fmtTC(S.frame / S.F);
  };
  on("frame", updFrameUI);
  S.seekFrame = seekFrame;
  S.togglePlay = togglePlay;
  S.video = video;
  S.setMode = setMode;
  S.setCandLayer = async on_ => { cbCand.checked = on_; S.layers.cand = on_; if (on_) await ensureCandidates(); emit("view"); };
  S.flash = (n, box) => { S.pendingFlash = { n, box, t: performance.now() }; seekFrame(n); reveal(box); setTimeout(() => { S.pendingFlash = null; renderOverlay(); }, 2500); };

  // ------------------------------------------------------------------ layout
  // The wrap is sized to fit the stage times the zoom Z and scrolls inside vport, so scale() (CSS px per video px) and
  // every overlay / pointer calculation already includes the zoom; only the preview canvas tracks the visible part.
  const scale = () => wrap.clientWidth / S.W;
  let Z = 1;
  function layout() {
    const r = S.W / S.H;
    let w = stage.clientWidth, hh = w / r;
    if (hh > stage.clientHeight) { hh = stage.clientHeight; w = hh * r; }
    wrap.style.width = Math.floor(w * Z) + "px"; wrap.style.height = Math.floor(hh * Z) + "px";
    renderOverlay(); drawPreview();
  }
  const ro = new ResizeObserver(layout); ro.observe(stage);

  // ------------------------------------------------------------------ zoom + pan
  function setZoom(z, cx, cy) { // (cx, cy): client point kept fixed; default the viewport centre
    z = clampZoom(z);
    if (Math.abs(z - Z) < 1e-3) return;
    const sr = vport.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
    if (cx == null) { cx = sr.left + sr.width / 2; cy = sr.top + sr.height / 2; }
    const fx = clamp((cx - wr.left) / wr.width, 0, 1), fy = clamp((cy - wr.top) / wr.height, 0, 1);
    Z = z;
    vport.classList.toggle("zoomed", Z > 1);
    layout();
    vport.scrollLeft = anchorScroll(wrap.offsetLeft + fx * wrap.offsetWidth, cx - sr.left, vport.scrollWidth, vport.clientWidth);
    vport.scrollTop = anchorScroll(wrap.offsetTop + fy * wrap.offsetHeight, cy - sr.top, vport.scrollHeight, vport.clientHeight);
    bZFit.textContent = Math.round(Z * 100) + "%"; bZFit.classList.toggle("on", Z > 1);
    bZOut.disabled = Z <= 1; bZIn.disabled = Z >= 8;
    drawPreview(); emit("zoom", Z);
  }
  function reveal(box) { // scroll a video-px box into view when zoomed in
    if (Z <= 1 || !box) return;
    const s = scale(), ox = wrap.offsetLeft, oy = wrap.offsetTop;
    vport.scrollLeft = revealScroll(vport.scrollLeft, ox + box[0] * s, ox + box[2] * s, vport.clientWidth, vport.scrollWidth);
    vport.scrollTop = revealScroll(vport.scrollTop, oy + box[1] * s, oy + box[3] * s, vport.clientHeight, vport.scrollHeight);
  }
  S.setZoom = setZoom; S.reveal = reveal; S.zoom = () => Z;
  bZOut.disabled = true;
  vport.addEventListener("wheel", ev => { // Ctrl/Cmd+wheel, and trackpad pinch (Chrome/Firefox send it as ctrl+wheel)
    if (!(ev.ctrlKey || ev.metaKey)) return;
    ev.preventDefault();
    setZoom(Z * wheelFactor(ev.deltaMode === 1 ? ev.deltaY * 16 : ev.deltaY), ev.clientX, ev.clientY);
  }, { passive: false });
  let gz = 1; // Safari pinch
  vport.addEventListener("gesturestart", ev => { ev.preventDefault(); gz = Z; });
  vport.addEventListener("gesturechange", ev => { ev.preventDefault(); setZoom(gz * ev.scale, ev.clientX, ev.clientY); });
  vport.addEventListener("pointerdown", ev => { // drag empty video (or middle-drag anywhere) to pan; boxes / tools claim theirs first
    if (ev.defaultPrevented || Z <= 1 || !(ev.button === 0 || ev.button === 1)) return;
    ev.preventDefault();
    const st = { x: ev.clientX, y: ev.clientY, l: vport.scrollLeft, t: vport.scrollTop };
    vport.classList.add("panning");
    const mv = e => { vport.scrollLeft = st.l - (e.clientX - st.x); vport.scrollTop = st.t - (e.clientY - st.y); };
    const up = () => { window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); vport.classList.remove("panning"); };
    window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
  });
  let scrollRaf = 0;
  vport.addEventListener("scroll", () => { if (!scrollRaf) scrollRaf = requestAnimationFrame(() => { scrollRaf = 0; drawPreview(); }); });

  // ------------------------------------------------------------------ overlay
  const els = new Map();
  function ensureEl(o) {
    let e = els.get(o.id); if (e) return e;
    const box = h("div", { class: "box", dataset: { id: o.id } }, h("span", { class: "lab" }), ...["nw", "ne", "sw", "se"].map(k => h("i", { class: "hd " + k, dataset: { k } })));
    const dil = h("div", { class: "dil" });
    box.addEventListener("pointerdown", ev => { if (ev.button === 0) boxDown(ev, o.id); });
    box.addEventListener("contextmenu", ev => boxMenu(ev, o.id));
    // clicking the label selects the object and reveals it in the objects panel (no drag, no redact toggle)
    box.firstChild.addEventListener("pointerdown", ev => {
      if (ev.button !== 0 || S.tool === "brush" || S.rendered) return;
      ev.stopPropagation(); ev.preventDefault();
      video.pause();
      E.clickSelect(o.id, { toggle: ev.shiftKey || ev.metaKey || ev.ctrlKey });
      if (S.sel.has(o.id)) S.revealObject?.(o.id);
    });
    overlay.append(dil, box);
    e = { box, dil, lab: box.firstChild, vis: false }; els.set(o.id, e); return e;
  }
  const candEls = [];
  let flashEl = null;
  function renderOverlay() {
    if (!S.plan) return;
    const s = scale(), n = S.frame;
    const prev = S.mode === "preview", ex = S.mode === "exact", playing = !video.paused && !video.ended;
    overlay.classList.toggle("preview", prev); overlay.classList.toggle("exactm", ex);
    overlay.classList.toggle("drawing", S.tool === "brush");
    const live = new Set();
    // Boxes follow the object filter (as the objects list / timeline do); selected objects and the one being
    // dragged stay shown so a region just drawn or picked is never edited blind. The preview still paints all.
    const filt = filterOn();
    for (let i = 0; i < S.plan.objects.length; i++) {
      const o = S.plan.objects[i], sp = S.spans[i];
      if (n < sp[0] || n > sp[1]) continue;
      if (filt && !passesFilter(o) && !S.sel.has(o.id) && !(S.drag && S.drag.id === o.id)) continue;
      const r = curRaw(o, n); if (!r) continue;
      live.add(o.id);
      const e = ensureEl(o);
      const isSel = S.sel.has(o.id);
      e.box.style.setProperty("--c", col(o)); e.dil.style.setProperty("--c", col(o));
      e.box.style.display = "block"; e.vis = true;
      e.box.style.left = r[0] * s + "px"; e.box.style.top = r[1] * s + "px";
      e.box.style.width = (r[2] - r[0]) * s + "px"; e.box.style.height = (r[3] - r[1]) * s + "px";
      // Box kind (◆ keyframe: solid, thicker / ~ interpolated, held, scene-warped: dashed) is editing detail. During
      // playback detector keys land every few frames, so it would toggle several times a second; show it only paused.
      const k = playing ? null : keyAt(o, n);
      const cl = ["box"]; if (!o.enabled) cl.push("off"); if (isSel) cl.push("sel"); if (S.primary === o.id) cl.push("pri");
      if (!playing) cl.push("k-" + (k ? "key" : r[4])); if (ex) cl.push("faint");
      e.box.className = cl.join(" ");
      e.lab.textContent = `${o.label || o.id}${o.enabled ? "" : " (NOT REDACTED)"}${playing ? "" : k ? " ◆" : r[4] === "interp" ? " ~" : ""}`;
      const m = o.enabled && S.layers.dilated && !ex ? curMat(o, n) : null;
      if (m) {
        e.dil.style.display = "block";
        e.dil.style.left = m[0] * s + "px"; e.dil.style.top = m[1] * s + "px";
        e.dil.style.width = (m[2] - m[0]) * s + "px"; e.dil.style.height = (m[3] - m[1]) * s + "px";
      } else e.dil.style.display = "none";
    }
    for (const [id, e] of els) if (!live.has(id)) { if (e.vis) { e.box.style.display = "none"; e.dil.style.display = "none"; e.vis = false; } if (!objById(id)) { e.box.remove(); e.dil.remove(); els.delete(id); } }
    // possible-face candidates
    candEls.forEach(c => c.remove()); candEls.length = 0;
    if (S.layers.cand && S.cand.frames.has(n) && !ex) {
      for (const d of S.cand.frames.get(n)) {
        const c = h("div", { class: "cand" + (d.covered ? " covered" : ""), title: d.covered ? "possible face (already covered)" : "possible face: click or press R to redact + track" },
          h("span", { class: "lab" }, `${d.score.toFixed(2)}${d.covered ? "" : " R"}`));
        c.style.left = d.box[0] * s + "px"; c.style.top = d.box[1] * s + "px"; c.style.width = (d.box[2] - d.box[0]) * s + "px"; c.style.height = (d.box[3] - d.box[1]) * s + "px";
        if (!d.covered) c.addEventListener("pointerdown", ev => { ev.stopPropagation(); ev.preventDefault(); E.redactCandidate(n, d.box); });
        overlay.append(c); candEls.push(c);
      }
    }
    if (flashEl) { flashEl.remove(); flashEl = null; }
    if (S.pendingFlash && S.pendingFlash.n === n && S.pendingFlash.box) {
      const b = S.pendingFlash.box;
      flashEl = h("div", { class: "flash" }); flashEl.style.left = b[0] * s + "px"; flashEl.style.top = b[1] * s + "px"; flashEl.style.width = (b[2] - b[0]) * s + "px"; flashEl.style.height = (b[3] - b[1]) * s + "px";
      overlay.append(flashEl);
    }
    $("#modebadge").textContent = S.rendered ? "RENDERED OUTPUT (no overlay)" : ex ? "EXACT PREVIEW (server render path)" : prev ? "PREVIEW (approximation)" : "";
  }

  // ------------------------------------------------------------------ preview (canvas approximation of paint_planes)
  const pctx = pv.getContext("2d");
  const tmp = document.createElement("canvas"), tctx = tmp.getContext("2d", { willReadFrequently: false });
  function drawPreview() {
    const on_ = S.mode === "preview" && !S.rendered;
    pv.style.display = on_ ? "block" : "none";
    if (!on_) return;
    // the canvas covers only the visible part of the (possibly zoomed) wrap, at device resolution
    const sx = vport.scrollLeft - wrap.offsetLeft, sy = vport.scrollTop - wrap.offsetTop;
    const x0 = Math.max(0, sx), y0 = Math.max(0, sy);
    const x1 = Math.min(wrap.clientWidth, sx + vport.clientWidth), y1 = Math.min(wrap.clientHeight, sy + vport.clientHeight);
    const d = dpr(), cw = Math.max(1, Math.round((x1 - x0) * d)), ch = Math.max(1, Math.round((y1 - y0) * d));
    if (pv.width !== cw || pv.height !== ch) { pv.width = cw; pv.height = ch; }
    Object.assign(pv.style, { left: x0 + "px", top: y0 + "px", width: x1 - x0 + "px", height: y1 - y0 + "px" });
    pctx.setTransform(1, 0, 0, 1, 0, 0);
    pctx.clearRect(0, 0, pv.width, pv.height);
    if (!video.videoWidth) return;
    pctx.setTransform(d, 0, 0, d, -x0 * d, -y0 * d);
    const k = scale(), kx = video.videoWidth / S.W, ky = video.videoHeight / S.H;
    const block = S.plan.render.block_px || 32;
    const pix = [], solid = [];
    for (let i = 0; i < S.plan.objects.length; i++) {
      const o = S.plan.objects[i], sp = S.spans[i];
      if (!o.enabled || S.frame < sp[0] || S.frame > sp[1]) continue;
      const m = curMat(o, S.frame); if (!m) continue;
      (m[4] === "solid" ? solid : pix).push(m);
    }
    pctx.imageSmoothingEnabled = false;
    for (const m of pix) { // all pixelate boxes first (plan order), then solid wins overlaps - as common.paint
      // frame-anchored grid (as common.paint): downscale the grid-aligned rect around the box to one pixel per
      // cell, upscale it back clipped to the box - cell values do not change when the box wobbles
      const gx0 = Math.floor(m[0] / block) * block, gy0 = Math.floor(m[1] / block) * block;
      const nx = Math.ceil(m[2] / block) - gx0 / block, ny = Math.ceil(m[3] / block) - gy0 / block;
      const gx1 = Math.min(S.W, gx0 + nx * block), gy1 = Math.min(S.H, gy0 + ny * block);
      if (tmp.width !== nx || tmp.height !== ny) { tmp.width = nx; tmp.height = ny; }
      tctx.imageSmoothingEnabled = true; tctx.imageSmoothingQuality = "high";
      tctx.drawImage(video, gx0 * kx, gy0 * ky, (gx1 - gx0) * kx, (gy1 - gy0) * ky, 0, 0, nx, ny);
      pctx.save();
      pctx.beginPath(); pctx.rect(m[0] * k, m[1] * k, (m[2] - m[0]) * k, (m[3] - m[1]) * k); pctx.clip();
      pctx.drawImage(tmp, 0, 0, nx, ny, gx0 * k, gy0 * k, (gx1 - gx0) * k, (gy1 - gy0) * k);
      pctx.restore();
    }
    pctx.fillStyle = "#000";
    for (const m of solid) pctx.fillRect(m[0] * k, m[1] * k, (m[2] - m[0]) * k, (m[3] - m[1]) * k);
  }

  // exact frame from the server's render path (debounced; only while paused)
  let exactT = 0;
  function scheduleExact() {
    clearTimeout(exactT);
    if (S.mode !== "exact" || !video.paused) { return; }
    const n = S.frame;
    exactT = setTimeout(() => {
      exact.onload = () => { if (S.frame === n && S.mode === "exact") exact.style.opacity = 1; };
      exact.onerror = () => { toast("Exact preview not available for this frame", "warn", 2500); };
      exact.src = api.frameUrl(jid, n, "final");
    }, 120);
  }
  function setMode(m) {
    if (S.rendered) return;
    S.mode = m;
    for (const [k, b] of Object.entries(modeBtns)) b.classList.toggle("on", k === m);
    exact.style.display = m === "exact" ? "block" : "none"; exact.style.opacity = 0;
    if (m === "exact") { if (!video.paused) video.pause(); scheduleExact(); }
    renderOverlay(); drawPreview(); emit("view");
  }
  function setTool(t) {
    S.tool = t; bBrush.classList.toggle("on", t === "brush");
    if (t === "brush" && S.mode === "exact") setMode("outline");
    renderOverlay();
  }
  S.setTool = setTool;

  // watch the rendered output instead of the proxy (verification by eye)
  S.watchRender = async on_ => {
    S.rendered = on_;
    if (on_) { setMode("outline"); }
    const t = video.currentTime;
    video.src = on_ ? api.renderUrl(jid) : api.proxyUrl(jid);
    await new Promise(r => video.addEventListener("loadedmetadata", r, { once: true }));
    video.currentTime = t;
    overlay.style.display = on_ ? "none" : "block";
    renderOverlay(); drawPreview(); emit("view");
  };

  on("frame", ev => { renderOverlay(); drawPreview(); if (!ev || !ev.soft || true) scheduleExact(); });
  on("plan", () => { renderOverlay(); drawPreview(); scheduleExact(); });
  on("plan-soft", () => { renderOverlay(); drawPreview(); });
  on("sel", renderOverlay);
  on("view", () => { renderOverlay(); drawPreview(); });

  // ------------------------------------------------------------------ box direct manipulation
  function boxDown(ev, id) {
    if (S.tool === "brush" || S.rendered) return;
    ev.stopPropagation(); ev.preventDefault();
    const o = objById(id); if (!o) return;
    video.pause();
    const multi = ev.shiftKey || ev.metaKey || ev.ctrlKey;
    if (multi) E.select(id, { toggle: true }); else if (!S.sel.has(id) || S.sel.size > 1) E.select(id);
    const k = ev.target.dataset.k || "move", n = S.frame, r0 = curRaw(o, n);
    if (!r0) return;
    const st = { x: ev.clientX, y: ev.clientY, box: r0.slice(0, 4), moved: false };
    try { ev.currentTarget.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
    const mv = e => {
      const dx0 = e.clientX - st.x, dy0 = e.clientY - st.y;
      if (!st.moved && Math.hypot(dx0, dy0) < 3) return;
      st.moved = true;
      const s = scale(), dx = dx0 / s, dy = dy0 / s;
      let [x0, y0, x1, y1] = st.box;
      if (k === "move") { x0 += dx; x1 += dx; y0 += dy; y1 += dy; }
      else { if (k.includes("w")) x0 += dx; if (k.includes("e")) x1 += dx; if (k.includes("n")) y0 += dy; if (k.includes("s")) y1 += dy; }
      if (x1 - x0 < 4) { if (k.includes("w")) x0 = x1 - 4; else x1 = x0 + 4; }
      if (y1 - y0 < 4) { if (k.includes("n")) y0 = y1 - 4; else y1 = y0 + 4; }
      S.drag = { id, n, box: [x0, y0, x1, y1].map(v => Math.round(v * 100) / 100) };
      renderOverlay(); drawPreview();
    };
    const up = async () => {
      window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up);
      if (st.moved && S.drag) { const d = S.drag; await E.commitBox(d.id, d.n, d.box); S.drag = null; renderOverlay(); drawPreview(); emit("plan-soft"); }
      else if (!multi) E.toggleSelected();
    };
    window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
  }

  function boxMenu(ev, id) {
    const o = objById(id); if (!o || S.rendered) return;
    video.pause(); if (!S.sel.has(id)) E.select(id);
    const n = S.frame, isKey = !!keyAt(o, n), last = o.keys.length <= 1, manual = o.origin !== "detector";
    contextMenu(ev, [
      isKey ? ["Delete keyframe here", () => E.delKey(id, n), { danger: true, disabled: last, title: last ? "The only keyframe: delete the object instead" : "" }]
        : ["Add keyframe here", () => E.addKeyHere(o, n)],
      ["Edit...", () => S.showTab && S.showTab("edit")],
      [o.enabled ? "Don't redact" : "Redact", () => E.setEnabled([id], !o.enabled)],
      ["Delete object", () => E.deleteObject(id), { danger: true, disabled: !manual, title: manual ? "" : "Detected objects can't be deleted: switch redaction off instead" }],
    ]);
  }

  // new region: drag a rectangle on the video
  overlay.addEventListener("pointerdown", ev => {
    if (S.tool !== "brush" || ev.target !== overlay || S.rendered) return;
    ev.preventDefault(); video.pause();
    const rc = overlay.getBoundingClientRect(), s = scale();
    const x0 = clamp((ev.clientX - rc.left) / s, 0, S.W), y0 = clamp((ev.clientY - rc.top) / s, 0, S.H);
    const tmpEl = h("div", { class: "box brushing" }); overlay.append(tmpEl);
    const pos = e => [clamp((e.clientX - rc.left) / s, 0, S.W), clamp((e.clientY - rc.top) / s, 0, S.H)];
    const mv = e => { const [x1, y1] = pos(e); tmpEl.style.left = Math.min(x0, x1) * s + "px"; tmpEl.style.top = Math.min(y0, y1) * s + "px"; tmpEl.style.width = Math.abs(x1 - x0) * s + "px"; tmpEl.style.height = Math.abs(y1 - y0) * s + "px"; };
    const up = async e => {
      window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); tmpEl.remove();
      const [x1, y1] = pos(e), w = Math.abs(x1 - x0), hh = Math.abs(y1 - y0);
      setTool(null);
      if (w < 8 || hh < 8) return;
      const box = [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)].map(v => Math.round(v * 100) / 100);
      await E.createRegion(S.frame, box, { follow: S.brushFollow });
    };
    window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
  });

  // ------------------------------------------------------------------ timeline + panels
  buildTimeline(tpl);
  buildSide(side);

  // ------------------------------------------------------------------ keyboard (ARCHITECTURE 10)
  const help = h("div", { class: "help hidden" }, h("div", { class: "panel" }, h("h3", {}, "Keyboard"),
    h("table", { class: "keys" }, ...[
      ["Space", "play / pause"], ["Left / Right", "step 1 frame (Shift: 10, Alt: 1 s)"], ["Home / End", "first / last frame"],
      ["J / K", "next / previous review item"], ["Enter", "accept current item"], ["D", "toggle redaction of selected object(s)"],
      ["R", "redact the uncovered possible face / item box here (tracks it)"], ["B", "new region: draw a box"], ["T", "track the selected object from this frame (follow object)"],
      ["I", "add keyframe at this frame (current box)"], ["X / right-click", "delete keyframe at this frame (or right-click a keyframe on the timeline / a box)"], ["[ / ]", "span start / end = this frame"],
      [", / .", "previous / next keyframe or span end"], ["Tab / Shift+Tab", "next / previous object"], ["P", "preview (approx) on / off"], ["E", "exact preview on / off"],
      ["L", "possible-face layer"], ["M / Shift+M", "next / previous uncovered possible face"], ["Z / Shift+Z", "undo / redo"], ["G", "triage sheet (grid of open review items / residuals)"], ["Backspace", "delete selected manual region"],
      ["+ / - / 0", "zoom in / out / fit (or Ctrl/⌘+scroll, pinch; drag empty video to pan)"],
      ["Esc", "cancel tool / clear selection"], ["?", "this help"]].map(([k, d]) => h("tr", {}, h("td", {}, h("kbd", {}, k)), h("td", {}, d)))),
    h("button", { onclick: () => helpToggle() }, "Close")));
  root.append(help);
  function helpToggle() { help.classList.toggle("hidden"); }
  S.helpToggle = helpToggle;

  const onKey = e => {
    const t = e.target, typing = t && (t.tagName === "INPUT" && !["checkbox", "radio", "range", "button"].includes(t.type) || t.tagName === "TEXTAREA" || t.tagName === "SELECT");
    if (e.key === "Escape") { if (!help.classList.contains("hidden")) helpToggle(); else if (S.tool) setTool(null); else if (!typing) E.select(null); if (typing) t.blur(); return; }
    if (typing) return;
    const mod = e.metaKey || e.ctrlKey; let hnd = true;
    const o = primary(), k = e.key;
    if (mod && (k === "z" || k === "Z")) { e.shiftKey ? E.redo() : E.undo(); }
    else if (mod && k === "y") E.redo();
    else if (mod || (e.altKey && !["ArrowLeft", "ArrowRight"].includes(k))) hnd = false;
    else if (k === "ArrowLeft") seekFrame(S.frame - (e.shiftKey ? 10 : e.altKey ? Math.round(S.F) : 1));
    else if (k === "ArrowRight") seekFrame(S.frame + (e.shiftKey ? 10 : e.altKey ? Math.round(S.F) : 1));
    else if (k === "Home") seekFrame(0); else if (k === "End") seekFrame(S.N - 1);
    else if (k === " ") togglePlay();
    else if (k === "z") E.undo(); else if (k === "Z") E.redo();
    else if (k === "j") stepItem(1); else if (k === "k") stepItem(-1);
    else if (k === "Enter") acceptItem();
    else if (k === "d" || k === "D") E.toggleSelected();
    else if (k === "r" || k === "R") redactHere();
    else if (k === "b" || k === "B") setTool(S.tool === "brush" ? null : "brush");
    else if (k === "t" || k === "T") { if (o) E.followObjectFor(o); else toast("Select an object (or draw one with B) first", "warn"); }
    else if (k === "i" || k === "I") { if (o) E.addKeyHere(o); }
    else if (k === "x" || k === "X") { if (o && keyAt(o, S.frame)) E.delKey(o.id, S.frame); }
    else if ((k === "[" || k === "]") && o) { const [s0, s1] = spanOf(o); k === "[" ? E.setSpan(o.id, S.frame, Math.max(s1, S.frame)) : E.setSpan(o.id, Math.min(s0, S.frame), S.frame); }
    else if (k === "," || k === ".") { if (o) { const n = nextKey(o, S.frame, k === "." ? 1 : -1); if (n !== undefined) seekFrame(n); } }
    else if (k === "Tab") { const objs = S.plan.objects; if (objs.length) { const i = objs.findIndex(x => x.id === S.primary); const nx = objs[(i + (e.shiftKey ? objs.length - 1 : 1)) % objs.length]; E.select(nx.id); const sp = spanOf(nx); if (S.frame < sp[0] || S.frame > sp[1]) seekFrame(sp[0]); const r = curRaw(nx, S.frame); if (r) reveal(r); } }
    else if (k === "p" || k === "P") setMode(S.mode === "preview" ? "outline" : "preview");
    else if (k === "e" || k === "E") setMode(S.mode === "exact" ? "outline" : "exact");
    else if (k === "l" || k === "L") S.setCandLayer(!S.layers.cand);
    else if (k === "g" || k === "G") openTriage();
    else if (k === "m" || k === "M") jumpCandidate(e.shiftKey ? -1 : 1);
    else if (k === "Backspace" || k === "Delete") { const ms = selected().filter(x => x.origin !== "detector"); if (ms.length) ms.forEach(x => E.deleteObject(x.id)); else toast("Only manual regions can be deleted; press D to switch a detected object off", "info"); }
    else if (k === "+" || k === "=") setZoom(stepZoom(Z, 1));
    else if (k === "-" || k === "_") setZoom(stepZoom(Z, -1));
    else if (k === "0") setZoom(1);
    else if (k === "?") helpToggle();
    else hnd = false;
    if (hnd) e.preventDefault();
  };
  document.addEventListener("keydown", onKey);
  async function redactHere() { // R: first uncovered candidate under the playhead, else the current review item's box
    const cands = (S.cand.frames.get(S.frame) || []).filter(c => !c.covered);
    if (cands.length) return E.redactCandidate(S.frame, cands[0].box);
    return redactItemBox();
  }

  // ------------------------------------------------------------------ live job updates (SSE)
  const unsubs = [
    subscribe("job", j => {
      if (j.id !== jid) return;
      const prev = S.job; S.job = j;
      if (prev.stages.verify.state !== "done" && j.stages.verify.state === "done") loadVerify();
      emit("job");
    }),
    subscribe("progress", p => { if (p.job_id === jid) { S.progress = p; emit("progress"); } }),
  ];
  window.onbeforeunload = null;

  layout();
  if (video.readyState < 1) await new Promise(r => video.addEventListener("loadedmetadata", r, { once: true }));
  layout();
  const q = new URLSearchParams((args[1] || ""));
  seekFrame(+q.get("n") || 0);
  if (q.get("sel")) E.select(q.get("sel"));
  updFrameUI();
  window.__review = { S, seekFrame, E }; // debugging / automation hook

  return () => {
    document.removeEventListener("keydown", onKey); ro.disconnect(); unsubs.forEach(u => u()); video.pause(); video.removeAttribute("src"); video.load();
    root.classList.remove("fullscreen"); delete window.__review;
  };
}
