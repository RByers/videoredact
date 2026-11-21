// Triage sheet: one thumbnail crop per open review item / residual cluster, keyboard-navigable, with explicit
// per-item or multi-select decisions (Redact / Not sensitive). Nothing is preselected and nothing auto-resolves.
import { api } from "./api.js";
import { h, clear, toast } from "./util.js";
import { S, emit, objById, newKey } from "./state.js";
import { resolveItem } from "./panels.js";
import * as E from "./edits.js";

const PCOL = { P0: "#ff4d4d", P1: "#ffb020", P2: "#4da3ff", P3: "#8a93a6" };
export const scoreOf = it => { const m = /score ([\d.]+)/.exec(it.note || ""); return m ? +m[1] : null; };
export const sizeOf = it => it.box ? [Math.round(it.box[2] - it.box[0]), Math.round(it.box[3] - it.box[1])] : null;
export function cropUrl(it) {
  const n = Math.round((it.n0 + it.n1) / 2);
  if (it.box) {
    const [x0, y0, x1, y1] = it.box, mx = Math.max(8, 0.5 * (x1 - x0)), my = Math.max(8, 0.5 * (y1 - y0));
    return api.frameUrl(S.jid, Math.max(0, Math.min(S.N - 1, n)), "source", { crop: [x0 - mx, y0 - my, x1 + mx, y1 + my].map(v => Math.round(v)).join(","), w: 220 });
  }
  const o = it.obj && objById(it.obj);
  return o ? api.thumbUrl(S.jid, o.id, Math.max(it.n0, Math.min(it.n1, n))) : null;
}

// Pure: ops that make `items` redacted. Item with a box and no object -> new region over its frames (union box at
// both ends); item pointing at an object -> that object is switched on.
export function redactOps(items, plan) {
  let k = 0;
  for (const o of plan.objects) { const m = /^m(\d+)$/.exec(o.id); if (m) k = Math.max(k, +m[1]); }
  const ops = [], enable = [];
  for (const it of items) {
    const o = it.obj ? plan.objects.find(x => x.id === it.obj) : null;
    if (o) { if (!o.enabled) enable.push(o.id); continue; }
    if (!it.box) continue;
    const keys = [newKey(it.n0, it.box)]; if (it.n1 !== it.n0) keys.push(newKey(it.n1, it.box));
    ops.push({ op: "put", object: { id: "m" + (++k), cls: "face", origin: "manual", enabled: true, style: null, keys, span: [it.n0, it.n1], follow: "none", flags: [], label: "triage " + it.id.slice(0, 8), track: null } });
  }
  if (enable.length) ops.push({ op: "bulk_set", ids: enable, enabled: true });
  return ops;
}

export function openTriage() {
  if (document.querySelector(".triage")) return;
  const sel = new Set();
  let fi = 0, changed = 0;
  const open = () => S.items.filter(i => !i.resolution);
  const info = h("b", {}), banner = h("div", { class: "warnbox small hidden" });
  const reason = h("input", { type: "text", class: "grow reason", placeholder: "reason, e.g. poster / reflection / not a person (required)", "aria-label": "Reason it is not sensitive" });
  const grid = h("div", { class: "tgrid", tabindex: 0, role: "listbox" });
  const bRed = h("button", { class: "primary", title: "R" }), bNs = h("button", { title: "Enter in the reason box" }, "Not sensitive");
  const root = h("div", { class: "triage", role: "dialog", "aria-label": "Triage sheet" }, h("div", { class: "panel tpanel" },
    h("div", { class: "row" }, h("h3", { class: "grow" }, "Triage sheet"), h("button", { onclick: close, title: "Esc" }, "Close")),
    h("div", { class: "row" }, info, h("span", { class: "grow" }),
      h("button", { onclick: () => { open().forEach(i => sel.add(i.id)); render(); }, title: "A" }, "Select all"),
      h("button", { onclick: () => { sel.clear(); render(); } }, "Select none")),
    h("div", { class: "row tbar" }, bRed, reason, bNs),
    banner, grid,
    h("div", { class: "dim small" }, "Arrows: move  -  Space: select  -  A: select all  -  R: redact  -  N: type a reason, Enter: not sensitive  -  G: jump to frame  -  Esc: close. Nothing is decided until you press a button.")));
  const targets = () => { const o = open(); const s = o.filter(i => sel.has(i.id)); return s.length ? s : o[fi] ? [o[fi]] : []; };
  function render() {
    const o = open(); fi = Math.max(0, Math.min(fi, o.length - 1));
    for (const id of [...sel]) if (!o.some(i => i.id === id)) sel.delete(id);
    info.textContent = `${o.length} open item(s), ${sel.size} selected`;
    const n = targets().length;
    bRed.textContent = `Redact ${sel.size ? sel.size + " selected" : n ? "this one" : ""}`.trim(); bRed.disabled = !n;
    bNs.disabled = !n; bNs.textContent = sel.size ? `Not sensitive (${sel.size})` : "Not sensitive";
    banner.classList.toggle("hidden", !changed); clear(banner);
    if (changed) banner.append(h("b", {}, `${changed} redaction(s) added: the render and verify report are out of date. `),
      h("button", { class: "primary", onclick: rerun }, "Render + verify again"));
    clear(grid);
    if (!o.length) grid.append(h("p", { class: "dim" }, "Nothing left to triage."));
    o.forEach((it, i) => {
      const sz = sizeOf(it), sc = scoreOf(it), url = cropUrl(it);
      grid.append(h("div", { class: "tcell" + (sel.has(it.id) ? " sel" : "") + (i === fi ? " foc" : ""), role: "option", "aria-selected": sel.has(it.id) ? "true" : "false", dataset: { id: it.id },
        onclick: () => { fi = i; sel.has(it.id) ? sel.delete(it.id) : sel.add(it.id); render(); } },
        h("div", { class: "timg" }, url ? h("img", { src: url, alt: "", loading: "lazy" }) : h("span", { class: "dim" }, "no crop"),
          h("span", { class: "prio sm", style: { background: PCOL[it.prio] } }, it.prio), h("i", { class: "tck" }, sel.has(it.id) ? "✓" : "")),
        h("div", { class: "tmeta" }, h("b", {}, it.kind.replace(/_/g, " ")), h("span", { class: "dim" }, ` frame ${it.n0}${it.n1 !== it.n0 ? "-" + it.n1 : ""}`)),
        h("div", { class: "dim small" }, `${sc != null ? "score " + sc.toFixed(2) + "  " : ""}${sz ? sz[0] + "x" + sz[1] + " px" : it.obj || ""}`),
        h("div", { class: "row tact" }, h("button", { class: "mini", onclick: e => { e.stopPropagation(); fi = i; sel.clear(); sel.add(it.id); doRedact(); } }, "Redact"),
          h("button", { class: "mini", onclick: e => { e.stopPropagation(); fi = i; sel.clear(); sel.add(it.id); render(); reason.focus(); } }, "Not sensitive"),
          h("button", { class: "mini", onclick: e => { e.stopPropagation(); jump(it); } }, "Go to"))));
    });
    const f = grid.children[fi]; if (f && f.scrollIntoView) f.scrollIntoView({ block: "nearest" });
  }
  async function doRedact() {
    const ts = targets(); if (!ts.length) return;
    const doable = ts.filter(t => t.box || (t.obj && objById(t.obj)));
    if (!doable.length) { toast("These items have no box or object to redact", "warn"); return; }
    const ops = redactOps(doable, S.plan);
    if (ops.length) { const r = await E.sendOps(ops, { note: `triage redact ${doable.length}` }); if (!r) return; }
    await Promise.all(doable.map(t => resolveItem(t, "fixed", "redacted via triage")));
    changed += doable.length; S.needsRerender = true; sel.clear(); render(); emit("items");
  }
  async function doNotSensitive() {
    const ts = targets(), why = reason.value.trim();
    if (!ts.length) return;
    if (!why) { reason.classList.add("need"); reason.focus(); toast("A reason is required to mark items not sensitive", "warn", 3000); return; }
    reason.classList.remove("need");
    await Promise.all(ts.map(t => resolveItem(t, "not_sensitive", why)));
    sel.clear(); render();
  }
  function jump(it) { const n = Math.round((it.n0 + it.n1) / 2); close(); if (it.box) S.flash(n, it.box); else S.seekFrame(n); }
  async function rerun() {
    try { await api.run(S.jid, ["render", "verify"], false); toast("Queued: render + verify", "ok", 2500); S.needsRerender = false; changed = 0; close(); if (S.showTab) S.showTab("output"); }
    catch (e) { toast(e.detail || e.message, "err", 7000); }
  }
  function cols() { const c = grid.children; if (c.length < 2) return 1; const t = c[0].offsetTop; let n = 0; while (n < c.length && c[n].offsetTop === t) n++; return Math.max(1, n); }
  const onKey = e => {
    const typing = e.target === reason;
    if (e.key === "Escape") { e.stopImmediatePropagation(); e.preventDefault(); if (typing) reason.blur(); else close(); return; }
    if (typing) { if (e.key === "Enter") { e.preventDefault(); doNotSensitive(); } e.stopImmediatePropagation(); return; }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target && e.target.tagName === "BUTTON" && (e.key === "Enter" || e.key === " ")) { e.stopImmediatePropagation(); return; } // native button activation
    const o = open(), k = e.key, c = cols(); let hnd = true;
    if (k === "ArrowRight") fi = Math.min(o.length - 1, fi + 1);
    else if (k === "ArrowLeft") fi = Math.max(0, fi - 1);
    else if (k === "ArrowDown") fi = Math.min(o.length - 1, fi + c);
    else if (k === "ArrowUp") fi = Math.max(0, fi - c);
    else if (k === "Home") fi = 0; else if (k === "End") fi = o.length - 1;
    else if (k === " " && o[fi]) { sel.has(o[fi].id) ? sel.delete(o[fi].id) : sel.add(o[fi].id); }
    else if (k === "a" || k === "A") { o.forEach(i => sel.add(i.id)); }
    else if (k === "r" || k === "R") { e.preventDefault(); e.stopImmediatePropagation(); doRedact(); return; }
    else if (k === "n" || k === "N") { e.preventDefault(); e.stopImmediatePropagation(); reason.focus(); return; }
    else if ((k === "g" || k === "G" || k === "Enter") && o[fi]) { e.preventDefault(); e.stopImmediatePropagation(); jump(o[fi]); return; }
    else hnd = false;
    if (hnd) { e.preventDefault(); render(); }
    e.stopImmediatePropagation();
  };
  function close() { window.removeEventListener("keydown", onKey, true); root.remove(); emit("items"); }
  window.addEventListener("keydown", onKey, true);
  bRed.onclick = doRedact; bNs.onclick = doNotSensitive;
  document.body.append(root); render(); grid.focus();
}
