// Browser self-tests: golden vectors for materialize.js, and frame accuracy of the seek / rVFC mapping.
import { materialise, motionContext, cellGrid } from "./materialize.js";
import { api } from "./api.js";

const q = new URLSearchParams(location.search);
const out = document.getElementById("out");
const log = s => { out.textContent += "\n" + s; };
const report = { golden: null, frames: null };
window.__selftest = report;

async function golden() {
  const url = q.get("vectors") || "/static/materialize_vectors.json";
  const vec = await (await fetch(url)).json();
  let checked = 0, bad = 0;
  const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  for (const c of vec.cases) {
    const ctx = motionContext(c.motion);
    for (const f of c.frames) {
      for (const [got, want, tag] of [[materialise(c.plan, f.n, ctx), f.expect, ""], [materialise(c.plan, f.n, ctx, true), f.expect_all, " all"]]) {
        checked++;
        if (!eq(got, want)) { bad++; log(`MISMATCH ${c.name} n=${f.n}${tag}: got ${JSON.stringify(got)} want ${JSON.stringify(want)}`); }
      }
    }
  }
  for (const g of vec.cell_grids) { checked++; if (!eq(cellGrid(...g.box, g.block_px), g.expect)) { bad++; log("MISMATCH cell grid " + JSON.stringify(g.box)); } }
  report.golden = { checked, bad, pass: bad === 0 };
  log(`golden: ${checked} checks, ${bad} mismatches -> ${bad ? "FAIL" : "PASS"}`);
}

// frame accuracy: seek to the frame middle, read the barcode from the presented pixels, compare with round(mediaTime * fps)
async function frames(jid) {
  const info = await api.job(jid);
  const ix = info.index, F = ix.proxy.fps[0] / ix.proxy.fps[1], N = ix.n_frames;
  const v = document.createElement("video"); v.muted = true; v.src = api.proxyUrl(jid); v.preload = "auto";
  await new Promise(r => v.addEventListener("loadedmetadata", r, { once: true }));
  const cv = document.createElement("canvas"); cv.width = v.videoWidth; cv.height = v.videoHeight;
  const cx = cv.getContext("2d", { willReadFrequently: true });
  const barcode = () => {
    cx.drawImage(v, 0, 0);
    let n = 0;
    for (let i = 0; i < 12; i++) { const d = cx.getImageData(8 * i + 4, v.videoHeight - 4, 1, 1).data; if (d[0] > 128) n |= 1 << i; }
    return n;
  };
  const present = () => new Promise(res => { v.requestVideoFrameCallback((now, md) => res(md)); });
  const seekTo = async n => {
    const p = present(), s = new Promise(r => v.addEventListener("seeked", r, { once: true }));
    v.currentTime = (n + 0.5) / F; await s;
    const md = await Promise.race([p, new Promise(r => setTimeout(() => r(null), 800))]);
    return md ? Math.round(md.mediaTime * F) : -1;
  };
  let seeks = 0, badSeek = 0, badMap = 0, steps = 0, badStep = 0, nomd = 0;
  const rnd = () => Math.floor(Math.random() * N);
  for (let i = 0; i < 100; i++) {
    const n = rnd(); const m = await seekTo(n); seeks++;
    if (m < 0) nomd++;
    if (barcode() !== n) badSeek++; if (m >= 0 && m !== n) badMap++;
  }
  let n = 40; await seekTo(n);
  for (let i = 0; i < 80; i++) { const d = i % 5 === 4 ? -1 : 1; n = Math.max(0, Math.min(N - 1, n + d)); const m = await seekTo(n); steps++; if (barcode() !== n) badStep++; if (m >= 0 && m !== n) badMap++; }
  report.frames = { seeks, badSeek, steps, badStep, badMap, noMediaTime: nomd, pass: !badSeek && !badStep && !badMap };
  log(`frames: ${seeks} random seeks (${badSeek} wrong frame), ${steps} steps (${badStep} wrong), mediaTime mapping mismatches ${badMap}, no rVFC ${nomd} -> ${report.frames.pass ? "PASS" : "FAIL"}`);
}

(async () => {
  out.textContent = "";
  try {
    if (q.get("golden")) await golden();
    if (q.get("frames")) await frames(q.get("frames"));
    if (!q.get("golden") && !q.get("frames")) log("nothing to do: pass ?golden=1 and/or ?frames=<job id>");
  } catch (e) { log("ERROR " + e.stack); report.error = String(e); }
  document.title = "selftest done";
})();
