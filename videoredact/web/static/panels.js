// Side panels of the review screen: Objects (risk-sorted, thumbnails, thumbnail sheet), Items (review queue),
// Edit (inspector + global style/buffer), Output (render / verify / export). Plus the possible-face scan aid.
import { api, ApiError } from "./api.js";
import { h, clear, toast, fmtDur, fmtClock, debounce, confirmDialog } from "./util.js";
import { S, on, emit, col, riskOf, visibleObjects, setFilter, scoreOf, scoreFilterOn, selected, primary, objById, keyAt, PRIO_RANK } from "./state.js";
import { materialise, spanOf } from "./materialize.js";
import * as E from "./edits.js";
import { openTriage } from "./triage.js";

const PCOL = { P0: "#ff4d4d", P1: "#ffb020", P2: "#4da3ff", P3: "#8a93a6" };

export function buildSide(root) {
  const tabs = {};
  let cur = "objects";
  const body = h("div", { class: "tabbody" });
  const bar = h("div", { class: "tabbar" });
  const defs = [["objects", "Objects"], ["items", "Review"], ["edit", "Edit"], ["output", "Output"]];
  for (const [id, label] of defs) tabs[id] = h("button", { class: "tab", onclick: () => show(id) }, label);
  bar.append(...Object.values(tabs));
  root.append(bar, body);
  const panes = { objects: objectsPane(), items: itemsPane(), edit: editPane(), output: outputPane() };
  for (const p of Object.values(panes)) body.append(p.el);
  function show(id) {
    cur = id;
    for (const [k, p] of Object.entries(panes)) { p.el.classList.toggle("hidden", k !== id); tabs[k].classList.toggle("on", k === id); if (k === id) p.render(); }
  }
  S.showTab = show;
  // bring an object into view in the side panel (the Edit tab already shows the selection)
  S.revealObject = id => { if (cur !== "edit") { if (cur !== "objects") show("objects"); panes.objects.reveal(id); } };
  const refreshBadges = () => {
    const open = S.items.filter(i => !i.resolution).length, p0 = S.items.filter(i => !i.resolution && i.prio === "P0").length;
    tabs.items.textContent = `Review (${open})`; tabs.items.classList.toggle("alert", p0 > 0);
    tabs.objects.textContent = `Objects (${S.plan.objects.length})`;
  };
  on("plan", () => { refreshBadges(); panes[cur].render(); recomputeCoverage(); });
  on("plan-soft", () => { panes[cur].render(); });
  // a new primary selection (from the timeline, video, keyboard) scrolls the objects list to it; a row that is already
  // visible (e.g. the one just clicked in the list) doesn't move
  let shownPri = null;
  on("sel", () => {
    if (cur === "objects" || cur === "edit") panes[cur].render();
    if (S.primary !== shownPri && cur === "objects" && S.primary) panes.objects.reveal(S.primary);
    shownPri = S.primary;
  });
  on("items", () => { refreshBadges(); if (cur === "items" || cur === "objects") panes[cur].render(); });
  on("job", () => { if (cur === "output") panes.output.render(); });
  on("progress", () => { if (cur === "output") panes.output.progress(); });
  on("view", () => { if (cur === "objects") panes.objects.render(); });
  on("frame", () => { if (cur === "edit") panes.edit.frame(); });
  refreshBadges();
  show("objects");
}

// ====================================================================================== possible-face scan aid
export async function ensureCandidates() {
  const c = S.cand;
  if (c.loaded || c.loading || c.none) return;
  c.loading = true;
  try {
    const r = await api.detections(S.jid, 0, S.N - 1, 0.1, S.threshold ?? 0.5);
    c.raw = r.frames || {};
    c.loaded = true;
    recomputeCoverage();
    if (!Object.keys(c.raw).length) toast("No possible-face candidates stored for this video", "info");
  } catch (e) { c.none = true; toast("Possible-face layer unavailable (" + (e.status === 404 ? "detection was skipped" : e.message) + ")", "warn"); S.layers.cand = false; }
  c.loading = false;
  emit("view");
}
let covSeq = 0;
function recomputeCoverage() {
  const c = S.cand; if (!c.loaded) return;
  const my = ++covSeq, ns = Object.keys(c.raw).map(Number).sort((a, b) => a - b);
  const frames = new Map(), unc = [];
  let i = 0;
  const step = () => {
    if (my !== covSeq) return;
    const t0 = performance.now();
    while (i < ns.length && performance.now() - t0 < 12) {
      const n = ns[i++], mats = materialise(S.plan, n, S.ctx);
      const ds = c.raw[n].map(d => {
        const box = d.slice(0, 4), area = (box[2] - box[0]) * (box[3] - box[1]);
        let cov = 0;
        for (const m of mats) { const iw = Math.min(box[2], m[2]) - Math.max(box[0], m[0]), ih = Math.min(box[3], m[3]) - Math.max(box[1], m[1]); if (iw > 0 && ih > 0) cov = Math.max(cov, iw * ih / area); }
        return { box, score: d[4], cls: d[5], covered: cov >= 0.5 };
      });
      frames.set(n, ds);
      if (ds.some(d => !d.covered)) unc.push(n);
    }
    if (i < ns.length) setTimeout(step, 0);
    else { c.frames = frames; c.uncovered = unc; emit("view"); }
  };
  step();
}
export function jumpCandidate(dir) {
  (S.layers.cand ? ensureCandidates() : S.setCandLayer(true)).then(() => {
    const u = S.cand.uncovered; if (!u.length) { toast("No uncovered possible faces", "ok"); return; }
    const t = dir > 0 ? u.find(n => n > S.frame) ?? u[0] : [...u].reverse().find(n => n < S.frame) ?? u[u.length - 1];
    S.seekFrame(t); emit("view");
  });
}

// ====================================================================================== review items
export function gotoItem(i, { visit = true } = {}) {
  const it = S.items[i]; if (!it) return;
  S.itemIdx = i;
  if (it.obj && objById(it.obj)) E.select(it.obj);
  const f = S.frame >= it.n0 && S.frame <= it.n1 ? S.frame : it.n0;
  if (it.box) S.flash(f, it.box); else S.seekFrame(f);
  if (visit && !it.visited) { it.visited = true; api.visit(S.jid, it.id).catch(() => { }); }
  emit("items");
}
export function stepItem(dir) {
  const n = S.items.length; if (!n) { toast("No review items", "info", 1500); return; }
  let i = S.itemIdx ?? (dir > 0 ? -1 : n);
  for (let t = 0; t < n; t++) { i = (i + dir + n) % n; if (!S.items[i].resolution) return gotoItem(i); }
  gotoItem((i + dir + n) % n); toast("All review items resolved", "ok", 1500);
}
export async function resolveItem(it, resolution, reason = "") {
  it.resolution = resolution; it.visited = true; emit("items");
  try { await api.visit(S.jid, it.id, resolution, reason); } catch (e) { toast("Could not save: " + (e.detail || e.message), "err"); }
}
export function acceptItem() {
  const it = S.items[S.itemIdx ?? -1] || S.items.find(i => !i.resolution);
  if (!it) return;
  if (it.prio === "P0" && it.kind === "residual") { toast("P0 residual: redact it (R) or mark it 'not sensitive' with a reason", "warn", 5000); return; }
  resolveItem(it, "accepted"); stepItem(1);
}
export async function redactItemBox() {
  const it = S.items[S.itemIdx ?? -1];
  if (!it || !it.box) { toast("Nothing to redact here: select a review item with a box, or enable possible faces (L)", "info", 3000); return; }
  const id = await E.redactCandidate(Math.max(it.n0, Math.min(it.n1, S.frame >= it.n0 && S.frame <= it.n1 ? S.frame : it.n0)), it.box);
  if (id) { await resolveItem(it, "fixed"); }
}
export async function loadVerify() {
  try { const r = await api.verify(S.jid); S.verify = r.data; S.verifyCurrent = r.headers.get("X-Verify-Current") === "1"; } catch (e) { S.verify = null; }
  try { S.items = (await api.review(S.jid)).items; } catch (e) { /* keep */ }
  if (S.verifyCurrent) S.needsRerender = false;
  emit("items"); emit("job");
}

function itemsPane() {
  const el = h("div", { class: "pane" });
  let nsFor = null; // item id whose inline "not sensitive" reason control is open
  const render = () => {
    clear(el);
    const open = S.items.filter(i => !i.resolution);
    el.append(h("div", { class: "row phead" }, h("b", { class: "grow" }, `${open.length} open / ${S.items.length} review items`),
      h("button", { class: "primary", title: "Thumbnail grid of every open item: decide many at once (G)", disabled: !open.length, onclick: () => openTriage() }, "Triage sheet"),
      h("button", { onclick: () => stepItem(-1), title: "K" }, "Prev"), h("button", { onclick: () => stepItem(1), title: "J" }, "Next")));
    if (S.needsRerender) el.append(h("div", { class: "warnbox small" }, "Redactions were added since the last verify. ",
      h("button", { onclick: async () => { try { await api.run(S.jid, ["render", "verify"], false); S.needsRerender = false; toast("Queued: render + verify", "ok", 2000); S.showTab("output"); } catch (e) { toast(e.detail || e.message, "err", 6000); } } }, "Render + verify again")));
    if (!S.items.length) el.append(h("p", { class: "dim" }, "No review items. Use the possible-face layer (L) to hunt for misses."));
    S.items.forEach((it, i) => {
      const cur = S.itemIdx === i;
      const r = h("div", { class: "item" + (cur ? " cur" : "") + (it.resolution ? " res" : "") + (it.visited ? " vis" : ""), dataset: { id: it.id }, onclick: () => gotoItem(i) },
        h("span", { class: "prio", style: { background: PCOL[it.prio] } }, it.prio),
        h("div", { class: "grow" }, h("b", {}, it.kind.replace(/_/g, " ")), h("span", { class: "dim" }, `  frames ${it.n0}-${it.n1}${it.obj ? "  " + it.obj : ""}`), it.note ? h("div", { class: "dim small" }, it.note) : null),
        it.resolution ? h("span", { class: "badge ok", title: it.reason || "" }, it.resolution.replace("_", " ")) : h("span", { class: "acts" },
          it.box ? h("button", { title: "Redact this box and track it (R)", onclick: e => { e.stopPropagation(); S.itemIdx = i; redactItemBox(); } }, "Redact") : null,
          h("button", { title: "Enter", onclick: e => { e.stopPropagation(); S.itemIdx = i; acceptItem(); } }, "Accept"),
          h("button", { class: "ns", title: "Not sensitive (needs a reason)", onclick: e => { e.stopPropagation(); nsFor = nsFor === it.id ? null : it.id; render(); const inp = el.querySelector(".nsform input"); if (inp) inp.focus(); } }, "Not sensitive")));
      el.append(r);
      if (nsFor === it.id && !it.resolution) {
        const inp = h("input", { type: "text", class: "grow", placeholder: "Why is this not sensitive? (audit log)", "aria-label": "Reason" });
        const ok = () => { const why = inp.value.trim(); if (!why) { inp.classList.add("need"); inp.focus(); return; } nsFor = null; resolveItem(it, "not_sensitive", why); };
        inp.addEventListener("keydown", e => { e.stopPropagation(); if (e.key === "Enter") ok(); else if (e.key === "Escape") { nsFor = null; render(); } });
        el.append(h("div", { class: "row nsform" }, inp, h("button", { class: "primary", onclick: ok }, "Confirm"), h("button", { onclick: () => { nsFor = null; render(); } }, "Cancel")));
      }
    });
  };
  return { el, render };
}

// ====================================================================================== objects list
function objectsPane() {
  const el = h("div", { class: "pane" });
  let sheet = false;
  const collapsed = { low: true };
  // filter changes go through setFilter so the timeline re-renders with this list (same visibleObjects())
  const search = h("input", { type: "search", placeholder: "filter id / label", class: "grow", oninput: debounce(e => { setFilter({ text: e.target.value }); }, 120) });
  const clsSel = h("select", { onchange: e => { setFilter({ cls: e.target.value }); } }, ["all", "face", "head", "plate", "text", "region"].map(c => h("option", { value: c }, c === "all" ? "all classes" : c)));
  const stSel = h("select", { onchange: e => { setFilter({ state: e.target.value }); } }, [["all", "on + off"], ["on", "redacted"], ["off", "not redacted"]].map(([v, l]) => h("option", { value: v }, l)));
  // detector-score band: e.g. 0 - 0.4 then "All shown: don't redact" to switch off a flood of weak false positives
  const scoreIn = (key, title) => h("input", { type: "number", min: 0, max: 1, step: 0.05, value: S.filter[key], class: "score", title,
    oninput: debounce(e => { const v = parseFloat(e.target.value); setFilter({ [key]: Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : (key === "smin" ? 0 : 1) }); }, 150) });
  const scoreBox = h("span", { class: "scoref", title: "Detector score range (best score over the object's detections). Narrowing it hides manual regions." },
    h("span", { class: "dim" }, "score"), scoreIn("smin", "Minimum detector score"), h("span", { class: "dim" }, "\u2013"), scoreIn("smax", "Maximum detector score"));
  const list = h("div", { class: "olist" });
  const bulk = h("div", { class: "bulk" });
  el.append(h("div", { class: "row filt" }, search, clsSel, stSel, scoreBox), bulk, list);
  const thumb = o => { const mid = o.keys[Math.floor(o.keys.length / 2)]; return api.thumbUrl(S.jid, o.id, mid ? mid[0] : undefined, mid ? mid.slice(1, 5).map(Math.round).join(",") : undefined); };
  // One <img> per thumbnail URL, re-attached on every render: rebuilding the rows (each selection / filter change)
  // must not abort and restart loads that are still waiting for the server's thumbnail sweep.
  let imgs = new Map(), imgsJob = null;
  const thumbImg = (o, cls) => {
    if (imgsJob !== S.jid) { imgs = new Map(); imgsJob = S.jid; }
    const url = thumb(o);
    let im = imgs.get(url);
    if (!im) { im = h("img", { src: url, loading: "lazy", alt: "" }); imgs.set(url, im); if (imgs.size > 20000) imgs.clear(); }
    im.className = cls || "";
    return im;
  };
  function render() {
    const objs = visibleObjects();
    clear(bulk);
    const selN = S.sel.size;
    bulk.append(
      h("span", { class: "dim" }, `${objs.length} shown, ${selN} selected`),
      h("span", { class: "grow" }),
      h("button", { title: "Switch redaction ON for every shown object", onclick: () => objs.length && E.setEnabled(objs.map(o => o.id), true) }, "All shown: redact"),
      h("button", { title: "Switch redaction OFF for every shown object (e.g. false positives of a class)", onclick: () => objs.length && confirmBulk(objs) }, "All shown: don't redact"),
      // always present (disabled with no selection) so the list below never shifts under the pointer
      h("button", { class: "selbulk", disabled: !selN, onclick: () => E.setEnabled([...S.sel], true) }, `Selected (${selN}): redact`), h("button", { class: "selbulk", disabled: !selN, onclick: () => E.setEnabled([...S.sel], false) }, `Selected (${selN}): don't`),
      h("button", { class: "tog" + (sheet ? " on" : ""), title: "Thumbnail sheet: click to multi-select, then bulk-set", onclick: () => { sheet = !sheet; render(); } }, "Sheet"));
    clear(list);
    const low = objs.filter(isLow), rest = objs.filter(o => !isLow(o));
    const CLS = ["face", "head", "plate", "text", "region"];
    const byCls = arr => CLS.map(c => [c, arr.filter(o => o.cls === c)]).filter(([, a]) => a.length);
    const group = (key, title, arr, extra) => {
      const open = !collapsed[key] || !!S.filter.text.trim() || scoreFilterOn(S.filter);
      const body = h("div", { class: "gbody" + (sheet ? " sheet" : "") + (open ? "" : " hidden") });
      if (open) for (const o of arr) body.append(sheet ? sheetCell(o) : listRow(o));
      const allSel = arr.length && arr.every(o => S.sel.has(o.id));
      return h("div", { class: "ogroup", dataset: { group: key } },
        h("div", { class: "ghead" },
          h("button", { class: "mini fold", "aria-expanded": open ? "true" : "false", title: "Collapse / expand", onclick: () => { collapsed[key] = open; render(); } }, open ? "\u25BE" : "\u25B8"),
          h("b", { class: "grow", onclick: () => { collapsed[key] = open; render(); } }, `${title} (${arr.length})`), extra ? h("span", { class: "dim small" }, extra) : null,
          h("button", { class: "mini", title: "Select every object in this group, then bulk-set below", onclick: () => { S.sel = new Set(allSel ? [] : arr.map(o => o.id)); S.primary = allSel ? null : arr[0].id; emit("sel"); render(); } }, allSel ? "deselect" : "select")),
        body);
    };
    for (const [c, arr] of byCls(rest)) list.append(group("c:" + c, c, arr));
    if (low.length) list.append(group("low", "Low-risk / already redacted", low, byCls(low).map(([c, a]) => `${c} ${a.length}`).join(", ")));
    if (!objs.length) list.append(h("p", { class: "dim" }, "No objects match."));
  }
  const isLow = o => o.enabled && riskOf(o) >= 400;
  function reveal(id) {
    const o = objById(id); if (!o || !visibleObjects().includes(o)) return;
    const key = isLow(o) ? "low" : "c:" + o.cls;
    if (collapsed[key]) { collapsed[key] = false; render(); }
    const row = [...list.querySelectorAll("[data-id]")].find(r => r.dataset.id === id);
    if (row) row.scrollIntoView({ block: "nearest" });
  }
  function confirmBulk(objs) {
    if (objs.length > 5 && !confirm(`Switch redaction OFF for ${objs.length} objects? (undoable with Z)`)) return;
    E.setEnabled(objs.map(o => o.id), false);
  }
  function badges(o) {
    const out = [];
    const open = S.items.filter(i => i.obj === o.id && !i.resolution);
    if (open.length) out.push(h("span", { class: "prio sm", style: { background: PCOL[open.map(i => i.prio).sort()[0]] }, title: open.map(i => i.kind).join(", ") }, open.map(i => i.prio).sort()[0]));
    for (const f of o.flags || []) out.push(h("span", { class: "flag" }, f.split(":")[0].replace(/_/g, " ")));
    if (o.origin !== "detector") out.push(h("span", { class: "flag man" }, o.follow === "none" ? "manual" : "manual/" + o.follow));
    return out;
  }
  function listRow(o) {
    const [a, b] = spanOf(o);
    const r = h("div", { class: "orow" + (S.sel.has(o.id) ? " sel" : "") + (S.primary === o.id ? " pri" : "") + (o.enabled ? "" : " off"), dataset: { id: o.id } },
      thumbImg(o, "th"),
      h("div", { class: "grow ot" }, h("div", {}, h("i", { class: "dot", style: { background: col(o) } }), h("b", {}, o.label || o.id), h("span", { class: "dim" }, `  ${o.cls} - ${o.style || "default"}`)),
        h("div", { class: "dim small" }, `frames ${a}-${b} - ${o.keys.length} key${o.keys.length > 1 ? "s" : ""}${scoreOf(o) != null ? ` - score ${scoreOf(o).toFixed(2)}` : ""}`), h("div", { class: "bdg" }, badges(o))),
      h("label", { class: "tgl", title: "Redact this object (D)", onclick: e => e.stopPropagation() },
        h("input", { type: "checkbox", checked: o.enabled, onchange: e => E.setEnabled([o.id], e.target.checked) }), h("span", {}, o.enabled ? "redact" : "off")),
      h("div", { class: "oacts" },
        h("button", { class: "mini", title: "Edit this object (keyframes, span, style...)", onclick: e => { e.stopPropagation(); E.select(o.id); if (S.frame < a || S.frame > b) S.seekFrame(a); S.showTab("edit"); } }, "Edit"),
        deleteBtn(o)));
    r.addEventListener("click", e => {
      const ids = visibleObjects().map(x => x.id);
      if (!E.clickSelect(o.id, { toggle: e.metaKey || e.ctrlKey, range: e.shiftKey && S.primary ? ids.slice(Math.min(ids.indexOf(S.primary), ids.indexOf(o.id)), Math.max(ids.indexOf(S.primary), ids.indexOf(o.id)) + 1) : null })) return;
      if (S.frame < a || S.frame > b) S.seekFrame(a);
    });
    return r;
  }
  function sheetCell(o) {
    const c = h("div", { class: "cell" + (S.sel.has(o.id) ? " sel" : "") + (o.enabled ? "" : " off"), title: `${o.label || o.id}  ${o.cls}  frames ${spanOf(o).join("-")}${scoreOf(o) != null ? `  score ${scoreOf(o).toFixed(2)}` : ""}  (${o.enabled ? "redacted" : "NOT redacted"})`, dataset: { id: o.id } },
      thumbImg(o), h("span", { class: "cl" }, o.label || o.id), h("i", { class: "st" }, o.enabled ? "■" : "□"));
    c.addEventListener("click", e => { if (e.detail > 1) return; E.select(o.id, { toggle: true }); });
    c.addEventListener("dblclick", () => { E.select(o.id); S.seekFrame(spanOf(o)[0]); });
    return c;
  }
  return { el, render, reveal };
}

// Two-click delete: the first click arms the button ("Confirm?"), a second click within 4 s deletes.
// Detector objects cannot be deleted (keeps the audit trail): switch redaction off instead.
export function deleteBtn(o, label = "Delete") {
  if (o.origin === "detector")
    return h("button", { class: "mini", disabled: true, title: "Detected objects can't be deleted (keeps the audit trail): untick 'redact' to switch it off", onclick: e => e.stopPropagation() }, label);
  let t = 0;
  const b = h("button", { class: "mini danger", title: "Delete this region (click twice to confirm; undo with Z)", onclick: e => {
    e.stopPropagation();
    if (b.classList.contains("armed")) { clearTimeout(t); E.deleteObject(o.id); return; }
    b.classList.add("armed"); b.textContent = "Confirm?";
    t = setTimeout(() => { b.classList.remove("armed"); b.textContent = label; }, 4000);
  } }, label);
  return b;
}

// ====================================================================================== inspector + global style
function editPane() {
  const el = h("div", { class: "pane" });
  const frameBits = new Set();
  function render() {
    clear(el); frameBits.clear();
    const o = primary(), n = S.sel.size;
    if (n > 1) el.append(h("div", { class: "group" }, h("h3", {}, `${n} objects selected`),
      h("div", { class: "row" }, h("button", { onclick: () => E.setEnabled([...S.sel], true) }, "Redact"), h("button", { onclick: () => E.setEnabled([...S.sel], false) }, "Don't redact"),
        h("label", {}, "Style"), styleSel(null, st => E.setStyle([...S.sel], st)))));
    if (o) el.append(inspector(o)); else if (n === 0) el.append(h("p", { class: "dim" }, "Select an object (click its box, row or timeline bar) to edit it; click it again or press Esc to deselect. Press B to draw a region."));
    el.append(globalStyle());
  }
  function styleSel(cur, fn) {
    return h("select", { onchange: e => fn(e.target.value) }, [["default", "default (" + S.plan.render.style + ")"], ["pixelate", "pixelate"], ["solid", "solid black"]].map(([v, l]) => h("option", { value: v, selected: (cur || "default") === v }, l)));
  }
  function inspector(o) {
    const [a, b] = spanOf(o);
    const spanA = h("input", { type: "number", class: "num", min: 0, max: S.N - 1, value: a }), spanB = h("input", { type: "number", class: "num", min: 0, max: S.N - 1, value: b });
    const applySpan = () => { const x = +spanA.value, y = +spanB.value; if (x !== a || y !== b) E.setSpan(o.id, x, y); };
    spanA.onchange = applySpan; spanB.onchange = applySpan;
    const followOpts = [["none", "keyframes only"], ...(S.hasMotion ? [["scene", "follow scene (camera motion)"]] : []), ["object", "follow object (tracked)"]];
    const here = keyAt(o, S.frame);
    return h("div", { class: "group" },
      h("h3", { class: "ins" }, h("i", { class: "dot", style: { background: col(o) } }), o.label ? `${o.label} ` : "", h("span", { class: "dim" }, `${o.id} - ${o.origin}`)),
      h("div", { class: "row" }, h("label", {}, "Label"), h("input", { type: "text", class: "grow", value: o.label || "", placeholder: o.id, onchange: e => E.setLabel(o.id, e.target.value) })),
      h("div", { class: "row" }, h("label", {}, "Redact"), h("label", { class: "chk inline" }, h("input", { type: "checkbox", checked: o.enabled, onchange: e => E.setEnabled([o.id], e.target.checked) }), o.enabled ? "yes" : "NO - will not be redacted"),
        h("label", {}, "Class"), h("select", { onchange: e => E.setCls(o.id, e.target.value) }, ["face", "head", "plate", "text", "region"].map(c => h("option", { value: c, selected: o.cls === c }, c)))),
      h("div", { class: "row" }, h("label", {}, "Style"), styleSel(o.style, st => E.setStyle([o.id], st))),
      h("div", { class: "row" }, h("label", {}, "Follow"),
        h("select", { title: "How the box moves between and around keyframes", onchange: e => { const v = e.target.value; if (v === "object") E.followObjectFor(o); else E.setFollow(o.id, v); } },
          followOpts.map(([v, l]) => h("option", { value: v, selected: o.follow === v }, l))),
        h("button", { title: "Run the tracker from this frame (T); result becomes editable keyframes", onclick: () => E.followObjectFor(o) }, "Track (T)")),
      !S.hasMotion ? h("div", { class: "dim small" }, "Motion analysis was skipped: follow-scene is not available.") : null,
      h("div", { class: "row" }, h("label", {}, "Span"), spanA, h("span", {}, "-"), spanB,
        h("button", { title: "[ : start = this frame", onclick: () => E.setSpan(o.id, S.frame, Math.max(S.frame, b)) }, "start=here"),
        h("button", { title: "] : end = this frame", onclick: () => E.setSpan(o.id, Math.min(a, S.frame), S.frame) }, "end=here")),
      h("div", { class: "row" }, h("b", {}, `Keyframes (${o.keys.length})`), h("span", { class: "grow" }),
        here && o.keys.length > 1 ? h("button", { title: "Delete the keyframe at this frame (X)", onclick: () => E.delKey(o.id, S.frame) }, "Remove key here")
          : h("button", { title: "I", disabled: !!here, onclick: () => E.addKeyHere(o) }, "Add key here"),
        h("button", { title: "Split the object at this frame", onclick: () => E.splitAt(o) }, "Split here"),
        o.origin !== "detector" ? deleteBtn(o, "Delete object") : null),
      h("div", { class: "keys-list" }, o.keys.map(k => h("div", { class: "krow" + (k[0] === S.frame ? " cur" : "") },
        h("a", { href: "#", onclick: e => { e.preventDefault(); S.seekFrame(k[0]); } }, "frame " + k[0]), h("span", { class: "dim" }, `${k[5]}  ${Math.round(k[1])},${Math.round(k[2])} - ${Math.round(k[3])},${Math.round(k[4])}`),
        h("span", { class: "grow" }), o.keys.length > 1 ? h("button", { class: "mini danger", title: "Delete this keyframe (undo with Z)", onclick: () => E.delKey(o.id, k[0]) }, "Delete") : null))),
      o.keys.length > 1 ? h("div", { class: "dim small" }, "Tip: right-click a keyframe diamond on the timeline to delete it.") : null,
      here ? h("div", { class: "dim small" }, "This frame is a keyframe (drag the box to move it).") : h("div", { class: "dim small" }, "Drag or resize the box on any frame in the span to add a keyframe there; boxes interpolate linearly between keyframes."),
      o.flags && o.flags.length ? h("div", { class: "bdg" }, o.flags.map(f => h("span", { class: "flag" }, f))) : null);
  }
  function globalStyle() {
    const rp = S.plan.render;
    const short = Math.min(S.plan.video.width, S.plan.video.height);   // block % is of the shorter side (presets.block_px_for)
    const send = debounce(patch => E.setRender({ ...structuredClone(S.plan.render), ...patch }), 250);
    const geo = (c, g) => h("tr", {}, h("td", {}, c),
      h("td", {}, h("input", { type: "number", class: "num s", min: 0, max: 100, step: 1, value: Math.round(g.margin_pct * 100), onchange: e => send({ classes: { ...rp.classes, [c]: { ...g, margin_pct: +e.target.value / 100 } } }) })),
      h("td", {}, h("input", { type: "number", class: "num s", min: 0, max: 100, step: 1, value: Math.round((g.margin_up_pct || 0) * 100), onchange: e => send({ classes: { ...rp.classes, [c]: { ...g, margin_up_pct: +e.target.value / 100 } } }) })),
      h("td", {}, h("input", { type: "number", class: "num s", min: 0, max: 200, step: 1, value: g.min_margin_px, onchange: e => send({ classes: { ...rp.classes, [c]: { ...g, min_margin_px: +e.target.value } } }) })));
    return h("div", { class: "group" }, h("h3", {}, "All objects: style and buffer"),
      h("div", { class: "row" }, h("label", {}, "Default style"),
        h("select", { onchange: e => E.setRender({ ...structuredClone(rp), style: e.target.value }) }, [["pixelate", "pixelate"], ["solid", "solid black"]].map(([v, l]) => h("option", { value: v, selected: rp.style === v }, l))),
        h("label", { title: "Pixelation cell size as a percentage of the video's shorter side" }, "Block"), h("input", { type: "number", class: "num", min: 0.5, max: 20, step: 0.5, value: +(rp.block_px / short * 100).toFixed(1), onchange: e => send({ block_px: Math.max(4, Math.round(short * Math.max(0.5, Math.min(20, +e.target.value || 3)) / 100)) }) }), h("span", { class: "dim" }, `% of frame (${rp.block_px} px)`)),
      h("div", { class: "row" }, h("label", {}, "Buffer "), h("b", { id: "msv" }, Math.round(rp.margin_scale * 100) + "%"),
        h("input", { type: "range", min: 0, max: 3, step: 0.1, value: rp.margin_scale, class: "grow", oninput: e => { document.getElementById("msv").textContent = Math.round(e.target.value * 100) + "%"; }, onchange: e => send({ margin_scale: +e.target.value }) })),
      h("table", { class: "tbl geo" }, h("thead", {}, h("tr", {}, h("th", {}, "class"), h("th", { title: "extra margin each side, % of box" }, "margin %"), h("th", { title: "extra on top, % of height" }, "up %"), h("th", { title: "minimum margin (codec bleed guard)" }, "min px"))),
        h("tbody", {}, Object.entries(rp.classes).map(([c, g]) => geo(c, g)))),
      h("div", { class: "dim small" }, "Margins are added around each detected / drawn box when rendering (outline mode shows them as the dotted area)."));
  }
  const frame = () => render_keys();
  const render_keys = debounce(() => { /* keep key highlight current without a full rebuild while scrubbing */
    const o = primary(); if (!o) return; el.querySelectorAll(".krow").forEach((r, i) => r.classList.toggle("cur", o.keys[i] && o.keys[i][0] === S.frame)); }, 50);
  return { el, render, frame };
}

// ====================================================================================== output: render / verify / export
function outputPane() {
  const el = h("div", { class: "pane" });
  let dest = "", name = "", report = false, force = false, volumes = null;
  const st = s => S.job.stages[s] || { state: "pending", fraction: 0 };
  const done = s => st(s).state === "done";
  const planRev = () => S.plan.rev;

  // overrideVerify: leave out the "verify FAILED" reason (the user may export anyway, see exportBlock)
  function gate(overrideVerify = false) {
    const r = [];
    if (!done("render")) r.push(st("render").state === "stale" ? "Render is out of date: the plan changed after the last render." : "Render has not run yet.");
    else if (!done("verify")) r.push(st("verify").state === "stale" ? "Verify is out of date: render again, then verify." : "Verify has not run yet.");
    else if (!S.verify) r.push("No verify report.");
    else {
      if (!S.verifyCurrent || S.verify.plan_rev !== planRev()) r.push(`The verify report is for plan rev ${S.verify.plan_rev}, the plan is rev ${planRev()}: render + verify again.`);
      if (S.verify.status === "fail" && !overrideVerify) r.push(`Verify status is FAIL: export is blocked until it passes${S.verify.residuals.length ? " (fix the " + S.verify.residuals.length + " residual(s) below)" : ""}.`);
    }
    const p0 = S.items.filter(i => i.prio === "P0" && !i.resolution).length;
    if (p0) r.push(`${p0} blocking (P0) review item(s) are still open.`);
    const p1 = S.items.filter(i => i.prio === "P1" && !i.visited && !i.resolution).length;
    if (p1) r.push(`${p1} P1 review item(s) not visited yet.`);
    if (!dest.trim()) r.push("Choose an export destination.");
    return r;
  }

  function render() {
    clear(el);
    const busy = ["queued", "running"].some(x => ["render", "verify", "export"].some(s => st(s).state === x));
    // --- render / verify
    el.append(h("div", { class: "group" }, h("h3", {}, "1. Render and verify"),
      h("div", { class: "stg" }, ["render", "verify", "export"].map(s => stageBar(s))),
      h("div", { class: "row" },
        h("button", { class: "primary", disabled: busy, onclick: () => runStages(["render", "verify"]) }, done("render") && st("render").state !== "stale" ? "Render + verify again" : "Render + verify"),
        h("label", { class: "chk inline" }, h("input", { type: "checkbox", checked: force, onchange: e => { force = e.target.checked; } }), "force full re-render"),
        h("span", { class: "grow" }),
        h("button", { class: "tog" + (S.rendered ? " on" : ""), disabled: !done("render") && st("render").state !== "stale", title: "Play the rendered file instead of the proxy", onclick: async () => { await S.watchRender(!S.rendered); render(); } }, S.rendered ? "Back to review" : "Watch render")),
      S.job.stages.render.state === "stale" ? h("div", { class: "warnbox small" }, "The plan changed since the last render. Render again.") : null));
    // --- verify report
    el.append(verifyBlock());
    // --- audio
    el.append(audioBlock());
    // --- export
    el.append(exportBlock());
    // --- backup of the review work
    el.append(h("div", { class: "group" }, h("h3", {}, "Back up review edits"),
      h("p", { class: "dim small" }, `Every edit is saved immediately to plan.json in this job's work folder (job ${S.jid}). Download a copy to keep it outside the work folder.`),
      h("div", { class: "row" },
        h("a", { class: "btn", href: `/api/jobs/${S.jid}/plan`, download: `${(S.job.label || S.jid).replace(/[^\w.-]+/g, "_")}.plan.rev${S.rev}.json` }, "Download plan.json"),
        importBtn()),
      h("p", { class: "dim small" }, "Import replaces all objects and style settings with the file's (same video only). It is one step: Z undoes it.")));
  }
  function importBtn() {
    const inp = h("input", { type: "file", accept: ".json,application/json", class: "hidden", onchange: async e => {
      const f = e.target.files[0]; e.target.value = ""; if (!f) return;
      const n = S.plan.objects.length;
      if (n && !confirm(`Replace the current ${n} object(s) and style settings with the contents of ${f.name}? (undo with Z)`)) return;
      await E.importPlan(await f.text());
    } });
    return h("span", {}, inp, h("button", { title: "Load a downloaded plan.json back into this job", onclick: () => inp.click() }, "Import plan.json..."));
  }

  function stageBar(s) {
    const v = st(s), p = S.progress && S.progress.stage === s && v.state === "running" ? S.progress : null;
    const frac = v.state === "done" ? 1 : p ? p.fraction : v.fraction || 0;
    return h("div", { class: "sbar st-" + v.state, dataset: { s } },
      h("span", { class: "lbl" }, s), h("span", { class: "meter" }, h("i", { style: { width: Math.round(frac * 100) + "%" } })),
      h("span", { class: "dim" }, v.state + (v.state === "running" ? ` ${Math.round(frac * 100)}%${p && p.eta_s != null ? " - " + fmtDur(p.eta_s) : ""}` : v.elapsed_s != null && v.state === "done" ? " " + fmtDur(v.elapsed_s) : "")),
      v.error ? h("div", { class: "err-t small" }, v.error) : null);
  }
  function progress() { for (const s of ["render", "verify", "export"]) { const old = el.querySelector(`.sbar[data-s="${s}"]`); if (old) old.replaceWith(stageBar(s)); } }

  async function runStages(stages) {
    try { await api.run(S.jid, stages, force); toast("Queued: " + stages.join(" + "), "ok", 2000); } catch (e) { toast(e.detail || e.message, "err", 7000); }
  }

  function verifyBlock() {
    const v = S.verify;
    const box = h("div", { class: "group" }, h("h3", {}, "2. Verify report"));
    if (!v) { box.append(h("p", { class: "dim" }, "No verify report yet.")); return box; }
    const cur = S.verifyCurrent && v.plan_rev === planRev() && done("verify");
    box.append(h("div", { class: "row" }, h("span", { class: "badge v-" + v.status }, v.status.toUpperCase()), h("span", { class: "dim" }, `plan rev ${v.plan_rev}, ${fmtClock(v.created)}${v.incremental ? ", incremental" : ""}`),
      cur ? null : h("span", { class: "badge warn" }, "NOT CURRENT"), v.validator && v.validator.independent === false ? h("span", { class: "badge warn" }, "validator not independent") : null));
    if (!cur) box.append(h("div", { class: "warnbox small" }, "This report does not match the current plan / render. It cannot be used for export."));
    box.append(h("table", { class: "tbl checks" }, h("tbody", {}, v.checks.map(c => h("tr", { class: "c-" + c.status },
      h("td", {}, h("span", { class: "badge v-" + c.status }, c.status)), h("td", {}, h("b", {}, c.id)), h("td", { class: "dim" }, c.detail,
        c.frames && c.frames.length ? h("div", {}, "frames: ", c.frames.slice(0, 12).map(n => h("a", { href: "#", class: "flink", onclick: e => { e.preventDefault(); S.video.pause(); S.seekFrame(n); } }, n + " ")), c.frames.length > 12 ? "..." : "") : null))))));
    if (v.residuals && v.residuals.length) {
      box.append(h("div", { class: "row" }, h("b", { class: "grow" }, `${v.residuals.length} residual detection(s) in the redacted output`), h("button", { class: "primary", onclick: () => openTriage() }, "Triage sheet")));
      v.residuals.forEach(r => box.append(h("div", { class: "res" },
        h("a", { href: "#", class: "flink", onclick: e => { e.preventDefault(); if (S.rendered) S.watchRender(false).then(() => S.flash(r.n, r.box)); else S.flash(r.n, r.box); } }, `frame ${r.n}`),
        h("span", { class: "dim" }, `  score ${r.score.toFixed(2)}, covered ${(r.covered * 100).toFixed(0)}%`), h("span", { class: "grow" }),
        h("button", { title: "Add a tracked face region at this box", onclick: async () => { await E.redactCandidate(r.n, r.box); } }, "Redact"))));
    }
    return box;
  }

  function audioBlock() {
    const a = S.plan.audio;
    const box = h("div", { class: "group" }, h("h3", {}, "Audio"));
    box.append(h("div", { class: "row" },
      h("label", { class: "opt inline" + (a.mode === "keep" ? " on" : "") }, h("input", { type: "radio", name: "amode", checked: a.mode === "keep", onchange: () => E.setAudio({ ...a, mode: "keep" }) }), "Keep"),
      h("label", { class: "opt inline" + (a.mode === "drop" ? " on" : "") }, h("input", { type: "radio", name: "amode", checked: a.mode === "drop", onchange: () => E.setAudio({ ...a, mode: "drop" }) }), "Drop audio track"),
      S.index.audio && !S.index.audio.present ? h("span", { class: "dim" }, "(this video has no audio)") : null));
    if (a.mode === "keep") {
      const t0 = h("input", { type: "number", class: "num", step: 0.1, min: 0, value: +(S.frame / S.F).toFixed(2) }), t1 = h("input", { type: "number", class: "num", step: 0.1, min: 0, value: +((S.frame + S.F * 2) / S.F).toFixed(2) });
      box.append(h("div", { class: "row" }, h("b", {}, "Mute ranges"), h("span", { class: "dim" }, "(+-150 ms padding is added when rendering)")),
        ...a.mute.map(([x, y], i) => h("div", { class: "krow" }, h("a", { href: "#", onclick: e => { e.preventDefault(); S.seekFrame(Math.round(x * S.F)); } }, `${x.toFixed(2)} s - ${y.toFixed(2)} s`), h("span", { class: "grow" }),
          h("button", { class: "mini", onclick: () => E.setAudio({ ...a, mute: a.mute.filter((_, j) => j !== i) }) }, "x"))),
        h("div", { class: "row" }, t0, h("span", {}, "-"), t1, h("button", { title: "Set start from the playhead", onclick: () => { t0.value = (S.frame / S.F).toFixed(2); } }, "start=here"),
          h("button", { title: "Set end from the playhead", onclick: () => { t1.value = (S.frame / S.F).toFixed(2); } }, "end=here"),
          h("button", { onclick: () => { const x = +t0.value, y = +t1.value; if (y > x) E.setAudio({ ...a, mute: [...a.mute, [x, y]].sort((p, q) => p[0] - q[0]) }); else toast("End must be after start", "warn"); } }, "Add mute")));
    }
    return box;
  }

  function exportBlock() {
    const reasons = gate();
    const ex = st("export");
    const destIn = h("input", { type: "text", class: "grow", value: dest, placeholder: "/Volumes/STICK/redacted", oninput: e => { dest = e.target.value; reasonsEl.replaceWith(mkReasons()); } });
    const mkReasons = () => {
      const r = gate(), busyEx = ["queued", "running"].includes(ex.state);
      // verify FAILED is the only thing in the way: offer the override (everything else still has to hold)
      const canOverride = r.length > 0 && gate(true).length === 0;
      const d = h("div", { class: "gate " + (r.length ? "blocked" : "open") }, r.length ? [h("b", {}, "Export blocked"), h("ul", {}, r.map(x => h("li", {}, x)))] : h("b", {}, "Gate open: render verified for this plan."));
      btn.disabled = !!r.length || busyEx;
      overrideBtn.hidden = !canOverride; overrideBtn.disabled = busyEx;
      reasonsEl = d; return d;
    };
    let reasonsEl; const btn = h("button", { class: "primary big", onclick: () => doExport(false) }, "Export to destination");
    const overrideBtn = h("button", { class: "danger", title: "Export although verification failed. The override is recorded in the export manifest and audit log.", onclick: async () => {
      const bad = (S.verify.checks || []).filter(c => c.status === "fail");
      const ok = await confirmDialog({
        title: "Export despite failed verification?", danger: true, confirm: "Export anyway",
        body: [h("p", {}, `Verification failed: ${bad.map(c => c.id).join(", ")}.`),
          ...bad.map(c => h("p", { class: "dim small" }, c.detail)),
          h("p", {}, "The exported video may not be redacted exactly as planned. The override is recorded in the export manifest and audit log.")],
      });
      if (ok) doExport(true);
    } }, "Export anyway (override failed verify)");
    const nm = h("input", { type: "text", class: "grow", value: name, placeholder: "redacted_" + S.jid + " (default; never the source name)", oninput: e => { name = e.target.value; } });
    const box = h("div", { class: "group" }, h("h3", {}, "3. Export"),
      h("div", { class: "row" }, h("label", {}, "Folder"), destIn,
        volumes ? h("select", { onchange: e => { if (e.target.value) { dest = e.target.value.replace(/\/$/, ""); render(); } } }, h("option", { value: "" }, "pick volume..."), volumes.filter(v => v.writable && v.name !== "Work disk").map(v => h("option", { value: v.path }, v.name))) : null),
      h("div", { class: "row" }, h("label", {}, "Name"), nm), h("label", { class: "chk" }, h("input", { type: "checkbox", checked: report, onchange: e => { report = e.target.checked; } }), "also write the verify report next to the video"),
      mkReasons(), h("div", { class: "row" }, btn, overrideBtn),
      ex.state === "done" ? h("div", { class: "okbox small" }, `Exported ${ex.args && ex.args.dest_dir ? "to " + ex.args.dest_dir + "/" + (ex.args.name || "") : ""} (${fmtClock(ex.finished)})`) : null);
    return box;
  }
  async function doExport(overrideVerify) {
    try { await api.exportJob(S.jid, dest.trim(), name.trim(), report, overrideVerify); toast(overrideVerify ? "Export queued (verify overridden)" : "Export queued", overrideVerify ? "warn" : "ok", 2500); }
    catch (e) { toast(e instanceof ApiError && e.status === 409 ? "Gate: " + (e.detail || "export refused") : "Export failed: " + (e.detail || e.message), "err", 9000); }
  }
  api.volumes().then(v => { volumes = v; const stick = v.find(x => x.removable && x.writable) || v.find(x => x.name === "Local exports (test)" && x.writable); if (stick && !dest) { dest = stick.path.replace(/\/$/, ""); } if (!el.classList.contains("hidden")) render(); }).catch(() => { });
  return { el, render, progress };
}
