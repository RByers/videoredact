// Batch setup: source volume + files with probe info, inline preview player, settings, live time / finish-time prediction, start batch.
import { api } from "./api.js";
import { h, clear, debounce, fmtDur, fmtClock, fmtBytes, toast } from "./util.js";

const LS = "vr.setup.v1";
const store = {
  get() { try { return JSON.parse(localStorage.getItem(LS) || "null"); } catch (e) { return null; } },
  set(v) { try { localStorage.setItem(LS, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};
const baseName = p => p.split("/").pop();

export async function mount(root) {
  const [pre, vols, hyg] = await Promise.all([api.presets(), api.volumes(), api.hygiene().catch(() => null)]);
  let settings = structuredClone(pre.defaults);
  const saved = store.get();
  if (saved && saved.settings) settings = { ...settings, ...Object.fromEntries(Object.entries(saved.settings).filter(([k]) => k in pre.defaults)), schema: pre.defaults.schema };
  const hygBad = hyg && Array.isArray(hyg.checks) ? hyg.checks.filter(c => c.status !== "pass") : [];
  for (const k of ["face", "plate", "text"]) settings.classes[k] = { ...(pre.defaults.classes[k] || { enabled: false }), ...(settings.classes[k] || {}) };

  const st = { vol: null, files: [], probes: {}, selected: new Set(), preview: null, est: null, estErr: null, busy: false };
  let alive = true;
  const volSel = h("select", { id: "vol" }, vols.map(v => h("option", { value: v.path }, `${v.name}  ${v.path}  (${fmtBytes(v.free_bytes)} free)${v.removable ? "" : " - not a drive"}`)));
  const filesBox = h("div", { class: "files" });
  // preview player: built once so re-rendering the file list never interrupts playback
  const pvVideo = h("video", { controls: true, preload: "metadata", playsinline: true });
  const pvMsg = h("div", { class: "pv-msg hidden" });
  const pvName = h("span", { class: "grow fname" });
  const pvInc = h("input", { type: "checkbox", onchange: e => toggle(st.preview, e.target.checked) });
  const pvPrev = h("button", { title: "Previous file", onclick: () => step(-1) }, "\u25C0 Prev");
  const pvNext = h("button", { title: "Next file", onclick: () => step(1) }, "Next \u25B6");
  const previewBox = h("section", { class: "col-preview pv-box hidden" },
    h("div", { class: "pv-stage" }, pvVideo, pvMsg),
    h("div", { class: "row pv-bar" }, pvName,
      h("label", { class: "chk pv-inc" }, pvInc, "Include"),
      pvPrev, pvNext, h("button", { title: "Close preview", onclick: () => openPreview(null) }, "\u2715")));
  // A <video> reports a failed HTTP fetch and an undecodable codec the same way, so ask the server which it was.
  const pvCantPlay = async () => {
    const src = pvVideo.getAttribute("src");
    if (!src) return;
    let msg = "This browser cannot play this file's video (codec or container not supported). It can still be processed.";
    try {
      const r = await fetch(src, { headers: { Range: "bytes=0-1" }, cache: "no-store" });
      if (!r.ok) {
        const b = await r.json().catch(() => ({}));
        msg = r.status === 404 && b.detail !== "no such path"
          ? "The server does not support previews yet: restart it (redact serve) to pick up the update."
          : `Could not load this file for preview (HTTP ${r.status}${b.detail ? ": " + b.detail : ""}).`;
      }
    } catch (e) { msg = "Could not reach the server to load this file."; }
    if (pvVideo.getAttribute("src") !== src) return;          // moved on to another file meanwhile
    pvMsg.textContent = msg;
    pvMsg.classList.remove("hidden");
  };
  pvVideo.addEventListener("error", pvCantPlay);
  // some codecs (e.g. Theora) "load" fine but decode no picture: no error event, just a 0x0 video
  pvVideo.addEventListener("loadedmetadata", () => { if (!pvVideo.videoWidth) pvCantPlay(); });
  const settingsBox = h("div", { class: "settings" });
  const predBox = h("div", { class: "pred" });
  const startBtn = h("button", { class: "primary big", onclick: start }, "Start batch");
  const nameIn = h("input", { type: "text", placeholder: "Batch name (optional)", value: "", class: "grow" });

  const predBar = h("footer", { class: "predbar" }, predBox, h("div", { class: "row" }, nameIn, startBtn));
  const page = h("div", { class: "page setup" },
    h("section", { class: "col-files" },
      h("h2", {}, "1. Source"),
      h("div", { class: "row" }, h("label", { for: "vol" }, "Volume"), volSel, h("button", { onclick: () => loadFiles() }, "Rescan")),
      filesBox),
    previewBox,
    h("section", { class: "col-settings" }, h("h2", {}, "2. Settings"), settingsBox,
      h("p", { class: "dim small" }, "This is a NON-COMMERCIAL DEMO build. ", h("a", { href: "#/licenses", id: "lic-link" }, "Licences and notices"))),
    predBar);
  // the page fills the window above the fixed prediction bar; each column scrolls on its own
  root.classList.add("fullscreen");
  root.append(page);
  const fitPredBar = () => page.style.setProperty("--predh", predBar.offsetHeight + "px");
  const predRO = new ResizeObserver(fitPredBar);
  predRO.observe(predBar);

  // ---------------------------------------------------------------- files
  async function loadFiles() {
    st.vol = volSel.value;
    clear(filesBox).append(h("p", { class: "dim" }, "Scanning..."));
    try { st.files = (await api.files(st.vol, 3)).filter(f => f.video); } catch (e) { st.files = []; toast("Could not list files: " + e.message, "err"); }
    const prevSel = saved && saved.vol === st.vol ? new Set(saved.selected || []) : new Set();
    st.selected = new Set(st.files.map(f => f.path).filter(p => prevSel.has(p)));
    st.probes = {};
    if (st.preview && !st.files.some(f => f.path === st.preview)) openPreview(null);
    renderFiles();
    if (st.files.length) {
      try { for (const p of await api.probe(st.files.map(f => f.path))) st.probes[p.path] = p; } catch (e) { toast("Probe failed: " + e.message, "err"); }
    }
    renderFiles();
    scheduleEstimate();
  }
  function renderFiles() {
    clear(filesBox);
    if (!st.files.length) { filesBox.append(h("p", { class: "dim" }, "No video files found on this volume.")); return; }
    const okFiles = st.files.filter(f => !(st.probes[f.path] && !st.probes[f.path].ok));
    const all = okFiles.length > 0 && okFiles.every(f => st.selected.has(f.path));
    const estOf = {};
    if (st.est) for (const f of st.est.files) estOf[f.path] = f;
    filesBox.append(h("div", { class: "frow head" },
      h("input", { type: "checkbox", checked: all, title: "Select all", onchange: e => { st.selected = e.target.checked ? new Set(okFiles.map(f => f.path)) : new Set(); renderFiles(); renderPreview(); scheduleEstimate(); } }),
      h("span", { class: "c-play" }),
      h("span", { class: "grow" }, `${st.files.length} video files, ${st.selected.size} selected`),
      h("span", { class: "c-dur" }, "Duration"), h("span", { class: "c-res" }, "Resolution"), h("span", { class: "c-size" }, "Size"), h("span", { class: "c-est" }, "Processing")));
    for (const f of st.files) {
      const p = st.probes[f.path];
      const bad = p && !p.ok;
      const e = estOf[f.path];
      filesBox.append(h("label", { class: "frow" + (bad ? " bad" : "") + (st.selected.has(f.path) ? " sel" : "") + (st.preview === f.path ? " cur" : "") },
        h("input", { type: "checkbox", checked: st.selected.has(f.path), disabled: bad, onchange: ev => toggle(f.path, ev.target.checked) }),
        h("button", { class: "mini c-play" + (st.preview === f.path ? " on" : ""), title: "Preview this video", "aria-label": `Preview ${f.rel}`, disabled: bad,
          onclick: ev => { ev.preventDefault(); openPreview(st.preview === f.path ? null : f.path); } }, "\u25B6"),
        h("span", { class: "grow fname", title: f.path }, f.rel),
        bad ? h("span", { class: "err-t", title: p.error }, "unreadable: " + (p.error || "")) : [
          h("span", { class: "c-dur" }, p ? fmtDur(p.duration_s) : "..."),
          h("span", { class: "c-res" }, p ? `${p.width}x${p.height} @${(+p.fps).toFixed(p.fps % 1 ? 2 : 0)}` : ""),
          h("span", { class: "c-size" }, fmtBytes(f.size)),
          h("span", { class: "c-est" }, e && st.selected.has(f.path) ? fmtDur(e.total_s) : "")]));
    }
  }
  function toggle(path, on) {
    if (!path || (st.probes[path] && !st.probes[path].ok)) return;
    on ? st.selected.add(path) : st.selected.delete(path);
    renderFiles(); renderPreview(); scheduleEstimate();
  }
  function openPreview(path) {
    if (path === st.preview) return;
    st.preview = path;
    pvMsg.classList.add("hidden");
    if (path) { pvVideo.src = api.sourceUrl(path); pvVideo.play().catch(() => { /* autoplay refused: controls remain */ }); }
    else { pvVideo.pause(); pvVideo.removeAttribute("src"); pvVideo.load(); }
    renderPreview(); renderFiles();
    if (path) filesBox.querySelector(".frow.cur")?.scrollIntoView({ block: "nearest" });
  }
  function step(d) {
    const ok = st.files.filter(f => !(st.probes[f.path] && !st.probes[f.path].ok));
    const i = ok.findIndex(f => f.path === st.preview);
    const n = ok[i + d];
    if (n) openPreview(n.path);
  }
  function renderPreview() {
    previewBox.classList.toggle("hidden", !st.preview);
    if (!st.preview) return;
    const f = st.files.find(x => x.path === st.preview);
    pvName.textContent = f ? f.rel : baseName(st.preview);
    pvName.title = st.preview;
    pvInc.checked = st.selected.has(st.preview);
    const ok = st.files.filter(x => !(st.probes[x.path] && !st.probes[x.path].ok));
    const i = ok.findIndex(x => x.path === st.preview);
    pvPrev.disabled = i <= 0; pvNext.disabled = i < 0 || i >= ok.length - 1;
  }
  volSel.addEventListener("change", () => loadFiles());

  // ---------------------------------------------------------------- settings
  const detOff = () => !settings.detect.enabled;
  function setS(path, v) {
    const keys = path.split(".");
    let o = settings;
    for (const k of keys.slice(0, -1)) o = o[k];
    o[keys.at(-1)] = v;
    store.set({ vol: st.vol, selected: [...st.selected], settings });
    renderSettings();
    scheduleEstimate();
  }
  function renderSettings() {
    clear(settingsBox);
    const cat = pre.classes;
    const dis = detOff();
    const preset = (id) => h("label", { class: "opt" + (settings.preset === id ? " on" : "") },
      h("input", { type: "radio", name: "preset", checked: settings.preset === id, disabled: dis, onchange: () => setS("preset", id) }),
      h("b", {}, pre.presets[id].label), h("span", { class: "dim" }, pre.presets[id].description),
      id === "fast" ? h("span", { class: "warn small" }, " For close-up / few-people footage only: it misses small or distant faces (audited on crowd footage). ") : "",
      id === "balanced" ? h("span", { class: "dim small" }, " Default: use this for anything with crowds.") : "");
    const headFb = settings.classes.face.head_fallback;
    const headEff = headFb === null || headFb === undefined ? pre.presets[settings.preset].head_fallback_default : headFb;
    settingsBox.append(
      h("div", { class: "group" }, h("h3", {}, "Skip automatic stages"),
        h("label", { class: "chk" }, h("input", { type: "checkbox", checked: !settings.detect.enabled, onchange: e => setS("detect.enabled", !e.target.checked) }),
          h("span", {}, h("b", {}, "Skip object detection"), h("span", { class: "dim" }, " - fully manual: ingest + empty plan, then straight to review"))),
        h("label", { class: "chk" }, h("input", { type: "checkbox", checked: !settings.motion.enabled, onchange: e => setS("motion.enabled", !e.target.checked) }),
          h("span", {}, h("b", {}, "Skip motion analysis"), h("span", { class: "dim" }, " - no follow-scene regions, no motion margin")))),
      h("div", { class: "group" + (dis ? " off" : "") }, h("h3", {}, "Speed / quality"), ["fast", "balanced", "thorough"].map(preset), h("div", { id: "thorwarn" })),
      h("div", { class: "group" + (dis ? " off" : "") }, h("h3", {}, "What to redact"),
        cat.map(c => {
          const inSettings = settings.classes[c.id] !== undefined && !c.manual_only;
          return h("label", { class: "chk" },
            h("input", { type: "checkbox", disabled: dis || c.manual_only, checked: inSettings && settings.classes[c.id].enabled, onchange: e => setS(`classes.${c.id}.enabled`, e.target.checked) }),
            h("span", {}, h("b", {}, c.label),
              c.experimental ? h("span", { class: "badge warn", title: "recall not validated; review carefully" }, "experimental") : null,
              c.manual_only ? h("span", { class: "badge", title: "draw with New region in review" }, "manual region only") : null,
              h("span", { class: "dim" }, c.default ? "" : "")));
        }),
        h("label", { class: "chk sub" }, h("input", { type: "checkbox", disabled: dis || !settings.classes.face.enabled, checked: headEff, onchange: e => setS("classes.face.head_fallback", e.target.checked) }),
          h("span", {}, "Also catch heads (turned-away / occluded faces)", h("span", { class: "dim" }, headFb == null ? " - preset default" : ""))),
        h("div", { class: "row" }, h("label", {}, "Face threshold ", h("b", { id: "thrv" }, settings.threshold.toFixed(2))),
          h("input", { type: "range", min: 0.05, max: 0.95, step: 0.05, value: settings.threshold, disabled: dis, class: "grow", oninput: e => { settings.threshold = +e.target.value; $thr(); }, onchange: e => setS("threshold", +e.target.value) }),
          h("span", { class: "dim" }, "lower = more boxes to review")),
        h("div", { class: "row", title: "When several face/head objects sit on the same person, a weaker one that overlaps a stronger one for at least this share of its time is merged into it (the merged box covers both). Lower merges more; 0 keeps every duplicate." },
          h("label", {}, "Merge duplicates ", h("b", { id: "mrgv" }, mrgText())),
          h("input", { type: "range", min: 0, max: 1, step: 0.05, value: settings.merge_overlap ?? 0.6, disabled: dis, class: "grow", oninput: e => { settings.merge_overlap = +e.target.value; $mrg(); }, onchange: e => setS("merge_overlap", +e.target.value) }),
          h("span", { class: "dim" }, "lower = fewer duplicate objects"))),
      h("div", { class: "group" }, h("h3", {}, "Redaction style"),
        h("div", { class: "row" },
          h("label", { class: "opt inline" + (settings.style === "pixelate" ? " on" : "") }, h("input", { type: "radio", name: "style", checked: settings.style === "pixelate", onchange: () => setS("style", "pixelate") }), "Pixelate"),
          h("label", { class: "opt inline" + (settings.style === "solid" ? " on" : "") }, h("input", { type: "radio", name: "style", checked: settings.style === "solid", onchange: () => setS("style", "solid") }), "Solid black"),
          h("label", { title: "Pixelation cell size as a percentage of the video's shorter side, so it looks the same at any resolution (3% = 32 px at 1080p, 65 px at 4K)" }, "Block size"), h("input", { type: "number", min: 0.5, max: 20, step: 0.5, value: settings.block_pct ?? 3, disabled: settings.style === "solid", class: "num", onchange: e => setS("block_pct", Math.max(0.5, Math.min(20, +e.target.value || 3))) }), h("span", { class: "dim" }, "% of frame")),
        h("div", { class: "row" }, h("label", {}, "Buffer around boxes ", h("b", { id: "bufv" }, Math.round(settings.margin_scale * 100) + "%")),
          h("input", { type: "range", min: 0, max: 3, step: 0.1, value: settings.margin_scale, class: "grow", oninput: e => { settings.margin_scale = +e.target.value; $buf(); }, onchange: e => setS("margin_scale", +e.target.value) }))),
      h("div", { class: "group" }, h("h3", {}, "Audio and output"),
        h("div", { class: "row" },
          h("label", { class: "opt inline" + (settings.audio === "keep" ? " on" : "") }, h("input", { type: "radio", name: "audio", checked: settings.audio === "keep", onchange: () => setS("audio", "keep") }), "Keep audio"),
          h("label", { class: "opt inline" + (settings.audio === "drop" ? " on" : "") }, h("input", { type: "radio", name: "audio", checked: settings.audio === "drop", onchange: () => setS("audio", "drop") }), "Drop audio"),
          h("span", { class: "dim" }, "mute ranges can be set per video in review")),
        h("div", { class: "row" }, h("label", {}, "Encoder quality"),
          h("select", { onchange: e => setS("quality", e.target.value) }, ["standard", "archival"].map(q => h("option", { value: q, selected: settings.quality === q }, q === "standard" ? "standard (VideoToolbox, fast)" : "archival (software, slow)"))))),
      hygBad.length ? h("div", { class: "panel warnbox" }, h("b", {}, "Hygiene warnings"), hygBad.map(f => h("div", {}, f.detail || JSON.stringify(f)))) : null);
  }
  const $thr = () => { const e = settingsBox.querySelector("#thrv"); if (e) e.textContent = settings.threshold.toFixed(2); };
  const mrgText = () => { const v = settings.merge_overlap ?? 0.6; return v > 0 ? Math.round(v * 100) + "% overlap" : "off"; };
  const $mrg = () => { const e = settingsBox.querySelector("#mrgv"); if (e) e.textContent = mrgText(); };
  const $buf = () => { const e = settingsBox.querySelector("#bufv"); if (e) e.textContent = Math.round(settings.margin_scale * 100) + "%"; };

  // ---------------------------------------------------------------- prediction
  const MORNING_H = 8; // a batch started in the evening should be done by 08:00 the next morning
  const morningAfter = iso => { const d = new Date(iso), m = new Date(d); m.setHours(MORNING_H, 0, 0, 0); if (m <= d) m.setDate(m.getDate() + 1); return m; };
  let seq = 0;
  const scheduleEstimate = debounce(async () => {
    const paths = [...st.selected].filter(p => !(st.probes[p] && !st.probes[p].ok));
    store.set({ vol: st.vol, selected: [...st.selected], settings });
    const my = ++seq;
    if (!paths.length) { st.est = null; st.estErr = null; renderPred(); renderFiles(); return; }
    st.busy = true; renderPred();
    try {
      const est = await api.estimate(paths, settings);
      if (my !== seq || !alive) return;
      st.est = est; st.estErr = null;
    } catch (e) { if (my !== seq) return; st.est = null; st.estErr = e.message; }
    st.busy = false;
    renderPred(); renderFiles();
  }, 200);
  function renderPred() {
    clear(predBox);
    const n = st.selected.size;
    startBtn.disabled = !n;
    if (!n) { predBox.append(h("span", { class: "dim" }, "Select files to see the predicted processing time.")); return; }
    if (st.estErr) { predBox.append(h("span", { class: "err-t" }, "Estimate failed: " + st.estErr)); return; }
    if (!st.est) { predBox.append(h("span", { class: "dim" }, "Estimating...")); return; }
    const e = st.est;
    const dl = morningAfter(e.start_at || new Date().toISOString()), late = new Date(e.finish_at) > dl;
    const tw = settingsBox.querySelector("#thorwarn"); if (tw) { clear(tw); if (late && settings.preset === "thorough" && settings.detect.enabled) tw.append(h("div", { class: "warnbox small" }, h("b", {}, "Thorough will not finish by morning. "), `Predicted finish ${fmtClock(e.finish_at)}, after ${String(MORNING_H).padStart(2, "0")}:00. Pick Balanced or Fast, or select fewer files.`)); }
    const stages = Object.keys(e.files[0]?.stages || {}).filter(s => e.files.some(f => f.stages[s] > 0));
    const totals = Object.fromEntries(stages.map(s => [s, e.files.reduce((a, f) => a + (f.stages[s] || 0), 0)]));
    predBox.append(
      h("div", { class: "big-num" }, h("span", { class: "lab" }, "Predicted processing"), h("b", {}, fmtDur(e.total_s)), st.busy ? h("span", { class: "dim" }, " updating...") : null),
      h("div", { class: "big-num" + (late ? " late" : "") }, h("span", { class: "lab" }, "Expected finish"), h("b", {}, fmtClock(e.finish_at))),
      late ? h("div", { class: "warnbox small latewarn" }, `Will not finish by ${String(MORNING_H).padStart(2, "0")}:00 (${fmtClock(dl.toISOString())})` + (settings.preset === "thorough" ? ": try the Balanced preset." : ": select fewer files or a faster preset.")) : "",
      h("div", { class: "dim small" }, `${n} file${n > 1 ? "s" : ""} - starts ${fmtClock(e.start_at)} - basis: ${e.basis}${e.history_factor && e.history_factor !== 1 ? ` (x${e.history_factor.toFixed(2)} from history)` : ""} - `,
        stages.map(s => `${s} ${fmtDur(totals[s])}`).join(", ")));
  }

  // ---------------------------------------------------------------- start
  async function start() {
    const paths = [...st.selected];
    if (!paths.length) return;
    startBtn.disabled = true;
    try {
      const b = await api.createBatch(nameIn.value.trim(), paths, settings, true);
      toast(`Batch started: ${b.jobs.length} job(s)`, "ok");
      location.hash = "#/queue";
    } catch (e) { toast("Could not start batch: " + (e.detail || e.message), "err", 8000); startBtn.disabled = false; }
  }

  renderSettings(); renderPred();
  const samplesVol = vols.find(v => v.name === "Sample videos");
  if (saved && saved.vol && [...volSel.options].some(o => o.value === saved.vol)) volSel.value = saved.vol;
  else if (samplesVol) volSel.value = samplesVol.path;   // demo default: the bundled sample clips
  loadFiles();
  return () => { alive = false; scheduleEstimate.cancel(); predRO.disconnect(); pvVideo.pause(); pvVideo.removeAttribute("src"); pvVideo.load(); };
}
