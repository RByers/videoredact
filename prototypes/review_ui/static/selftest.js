"use strict";
// Frame-accuracy + perf self-test. Run: /?selftest=1[&perf=1][&tag=name][&seeks=100&steps=150&play=5]
// Truth = barcode stamped into the proxy pixels (frame index), decoded from a canvas copy of the presented video frame.
(async () => {
  const q = new URLSearchParams(location.search), v = app.video, F = app.F, N = app.N, cell = app.meta.barcode_cell;
  const cv = document.createElement("canvas"), W = 26 * cell; cv.width = W; cv.height = cell;
  const cx = cv.getContext("2d", { willReadFrequently: true });
  const out = document.createElement("pre"); out.style.cssText = "position:fixed;left:8px;top:8px;z-index:99;background:#000c;color:#0f0;padding:6px;max-height:60%;overflow:auto;font-size:11px";
  document.body.appendChild(out); const log = s => { out.textContent += s + "\n"; };
  function decode() {
    cx.drawImage(v, 0, 0, W, cell, 0, 0, W, cell);
    const d = cx.getImageData(0, 0, W, cell).data, L = i => { const p = (((cell >> 1) * W) + i * cell + (cell >> 1)) * 4; return d[p] * .3 + d[p + 1] * .59 + d[p + 2] * .11; };
    const thr = (L(0) + L(1)) / 2; if (L(1) - L(0) < 100) return -1; let n = 0;
    for (let i = 2; i < 26; i++) n = n * 2 + (L(i) > thr ? 1 : 0); return n;
  }
  const seekTo = t => new Promise(res => {
    let md = null, seeked = false, done = false, id;
    const fin = () => { if (!done && md && seeked) { done = true; v.cancelVideoFrameCallback(id); res({ md }); } };
    const cb = (n, m) => { md = m; fin(); if (!done) id = v.requestVideoFrameCallback(cb); };
    id = v.requestVideoFrameCallback(cb);
    v.addEventListener("seeked", () => { seeked = true; setTimeout(fin, 0); }, { once: true });
    setTimeout(() => { if (!done) { done = true; v.cancelVideoFrameCallback(id); res({ md, timeout: true }); } }, 8000);
    v.currentTime = t;
  });
  const raf = () => new Promise(r => requestAnimationFrame(r));
  const cmp = async (exp, r, S) => {
    await raf(); const bc = decode(), idx = r.md ? app.frameFromMedia(r.md.mediaTime) : -2;
    if (r.timeout) { S.timeouts++; return; } // timeouts are counted separately, not as mismatches
    S.n++;
    if (bc !== exp) { S.displayed_ne_expected++; if (S.examples.length < 8) S.examples.push({ exp, bc, idx, mt: r.md && r.md.mediaTime }); }
    if (bc !== idx) S.mapping_mismatch++;
    if (bc !== app.shownFrame) S.overlay_mismatch++;
    if (r.md) S.maxMediaTimeErr = Math.max(S.maxMediaTimeErr, Math.abs(r.md.mediaTime * F - bc));
  };
  const newS = () => ({ n: 0, displayed_ne_expected: 0, mapping_mismatch: 0, overlay_mismatch: 0, timeouts: 0, maxMediaTimeErr: 0, examples: [] });
  let seed = 12345; const rnd = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
  const R = { tag: q.get("tag") || navigator.userAgent, ua: navigator.userAgent, meta: app.meta, objects: app.objs.length, hasRVFC: "requestVideoFrameCallback" in v };
  v.pause(); v.playbackRate = 1;
  log("barcode sanity..."); await seekTo((10 + .5) / F); log("decode(frame 10) = " + decode());

  // 1. random seeks (paused)
  let S = newS(); const K = +(q.get("seeks") || 100);
  for (let i = 0; i < K; i++) { const n = Math.floor(rnd() * N); await cmp(n, await seekTo((n + .5) / F), S); }
  R.paused_seek = S; log("paused seek: " + JSON.stringify({ ...S, examples: undefined }));

  // 1b. seek to exact frame boundary t = n/F (what a naive implementation does)
  S = newS();
  for (let i = 0; i < K; i++) { const n = Math.floor(rnd() * N); await cmp(n, await seekTo(n / F), S); }
  R.paused_seek_at_boundary = S; log("seek t=n/F: " + JSON.stringify({ ...S, examples: undefined }));

  // 2. frame-step forward then backward
  S = newS(); const steps = +(q.get("steps") || 150); let n = Math.floor(rnd() * (N - steps - 60)) + 50;
  await seekTo((n + .5) / F);
  for (let i = 0; i < steps; i++) { n++; await cmp(n, await seekTo((n + .5) / F), S); }
  for (let i = 0; i < 50; i++) { n--; await cmp(n, await seekTo((n + .5) / F), S); }
  R.step = S; log("step: " + JSON.stringify({ ...S, examples: undefined }));

  // 3. playback
  async function playback(rate, secs, label) {
    const S = { frames: 0, displayed_ne_mapped: 0, overlay_mismatch: 0, skipped: 0, duplicates: 0, examples: [] };
    await seekTo((20 + .5) / F); v.playbackRate = rate; let last = -1, stop = false;
    const cb = (now, m) => {
      const idx = app.frameFromMedia(m.mediaTime), bc = decode(); S.frames++;
      if (bc !== idx) { S.displayed_ne_mapped++; if (S.examples.length < 8) S.examples.push({ bc, idx, mt: m.mediaTime }); }
      if (bc !== app.shownFrame) S.overlay_mismatch++;
      if (last >= 0) { if (bc === last) S.duplicates++; else if (bc > last + 1) S.skipped += bc - last - 1; }
      last = bc; if (!stop) v.requestVideoFrameCallback(cb);
    };
    v.requestVideoFrameCallback(cb); await v.play().catch(e => { S.playError = String(e); });
    const t0 = performance.now(); while (performance.now() - t0 < secs * 1000 && !v.ended) await new Promise(r => setTimeout(r, 100));
    stop = true; v.pause(); v.playbackRate = 1; const pq = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : {};
    S.dropped = pq.droppedVideoFrames; S.total = pq.totalVideoFrames; log(`playback x${rate}: ` + JSON.stringify({ ...S, examples: undefined })); R["playback_x" + rate] = S;
  }
  await playback(1, +(q.get("play") || 6)); await playback(0.25, 4);

  // 4. perf with many boxes (only meaningful on a dataset with many objects)
  if (q.get("perf")) {
    R.perf = {};
    for (const [name, m, st] of [["review_outline", "review", null], ["preview_solid", "preview", "solid"], ["preview_blur", "preview", "blur"]]) {
      const saved = app.objs.map(o => [o.style, o.enabled, o.span]);
      app.objs.forEach(o => { o.enabled = true; o.span = [0, N - 1]; if (st) o.style = { ...o.style, type: st }; });
      app.setMode(m); await seekTo((30 + .5) / F); app.stats.length = 0;
      let frames = 0, t0 = 0, tEnd = 0; const cb = (now) => { if (!t0) t0 = now; tEnd = now; frames++; v.requestVideoFrameCallback(cb); };
      v.requestVideoFrameCallback(cb); await v.play(); await new Promise(r => setTimeout(r, 5000)); v.pause();
      const s = [...app.stats].sort((a, b) => a - b), pq = v.getVideoPlaybackQuality();
      let visible = app.objs.filter(o => app.frame >= o.span[0] && app.frame <= o.span[1]).length;
      R.perf[name] = { visibleBoxes: visible, renderMsMean: +(s.reduce((a, b) => a + b, 0) / s.length).toFixed(3), renderMsP95: +s[Math.floor(s.length * .95)].toFixed(3), presentedFps: +(frames / ((tEnd - t0) / 1000)).toFixed(1), dropped: pq.droppedVideoFrames, total: pq.totalVideoFrames };
      log(name + ": " + JSON.stringify(R.perf[name]));
      app.objs.forEach((o, i) => { o.style = saved[i][0]; o.enabled = saved[i][1]; o.span = saved[i][2]; });
    }
    app.setMode("review");
  }
  R.done = true; window.__selftest = R; log("DONE");
  try { await fetch("/api/selftest-report", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(R) }); } catch (e) { }
})();
