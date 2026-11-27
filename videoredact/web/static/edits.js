// Plan edits: every edit is an op list sent to POST plan/ops (CONTRACTS 5.4), serialised, then the plan is re-read.
import { api, ApiError } from "./api.js";
import { S, emit, setPlan, objById, primary, selected, curRaw, newKey, nextMId, keyAt } from "./state.js";
import { shotBounds, spanOf } from "./materialize.js";
import { toast } from "./util.js";

let chain = Promise.resolve();

function localApply(ops) { // optimistic mirror for the trivial ops so toggles feel instant
  for (const op of ops) {
    if (op.op === "set") {
      const o = objById(op.id); if (!o) continue;
      for (const f of ["enabled", "label", "cls", "follow"]) if (op[f] !== undefined) o[f] = op[f];
      if (op.style !== undefined) o.style = op.style === "default" ? null : op.style;
    } else if (op.op === "bulk_set") {
      for (const id of op.ids) { const o = objById(id); if (o) o.enabled = op.enabled; }
    }
  }
  emit("plan-soft");
}

export function sendOps(ops, opts = {}) {
  if (!ops.length) return Promise.resolve(null);
  if (ops.every(o => o.op === "set" || o.op === "bulk_set")) localApply(ops);
  const run = async () => {
    S.busy++; emit("busy");
    try {
      const resp = await api.ops(S.jid, S.rev, ops, opts.note || "");
      S.canUndo = resp.can_undo; S.canRedo = resp.can_redo;
      setPlan(await api.plan(S.jid));
      pruneSel();
      emit("edited", resp);
      return resp;
    } catch (e) {
      if (e instanceof ApiError && e.code === "stale_rev") toast("The plan was changed elsewhere; reloaded. Repeat your edit.", "warn", 6000);
      else toast("Edit failed: " + (e.detail || e.message), "err", 7000);
      try { setPlan(await api.plan(S.jid)); pruneSel(); } catch (e2) { /* ignore */ }
      return null;
    } finally { S.busy--; emit("busy"); }
  };
  const p = chain.then(run, run);
  chain = p.catch(() => { });
  return p;
}

function pruneSel() {
  for (const id of [...S.sel]) if (!objById(id)) S.sel.delete(id);
  if (S.primary && !objById(S.primary)) S.primary = S.sel.values().next().value || null;
  emit("sel");
}

async function historyOp(fn, what) {
  const run = async () => {
    S.busy++; emit("busy");
    try {
      const resp = await fn(S.jid, S.rev);
      S.canUndo = resp.can_undo; S.canRedo = resp.can_redo;
      setPlan(await api.plan(S.jid)); pruneSel(); emit("edited", resp);
      toast(`${what} (rev ${resp.rev})`, "ok", 1500);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && /nothing/.test(e.code || "")) toast(`Nothing to ${what.toLowerCase()}`, "info", 1500);
      else if (e instanceof ApiError && e.code === "stale_rev") { toast("Plan changed elsewhere; reloaded", "warn"); setPlan(await api.plan(S.jid)); }
      else toast(`${what} failed: ${e.detail || e.message}`, "err");
    } finally { S.busy--; emit("busy"); }
  };
  const p = chain.then(run, run); chain = p.catch(() => { }); return p;
}
export const undo = () => historyOp(api.undo, "Undo");
export const redo = () => historyOp(api.redo, "Redo");

// ---------------------------------------------------------------- selection
export function select(id, { add = false, toggle = false, range = null } = {}) {
  if (range) { for (const r of range) S.sel.add(r); S.primary = id; }
  else if (toggle) { if (S.sel.has(id)) { S.sel.delete(id); if (S.primary === id) S.primary = S.sel.values().next().value || null; } else { S.sel.add(id); S.primary = id; } }
  else if (add) { S.sel.add(id); S.primary = id; }
  else { S.sel = new Set(id ? [id] : []); S.primary = id || null; }
  emit("sel");
}
// a plain click on an object: selects it, or deselects it when it is already the only selection (click again to
// deselect). Modifier clicks (toggle / range) behave as select(). Returns whether the object ended up selected.
export function clickSelect(id, opts = {}) {
  if (!opts.toggle && !opts.range && !opts.add && S.sel.size === 1 && S.sel.has(id)) select(null);
  else select(id, opts);
  return S.sel.has(id);
}

// ---------------------------------------------------------------- simple edits
export const setEnabled = (ids, enabled) => ids.length === 1 ? sendOps([{ op: "set", id: ids[0], enabled }]) : sendOps([{ op: "bulk_set", ids, enabled }]);
export function toggleSelected() {
  const objs = selected(); if (!objs.length) return;
  const lead = primary() || objs[0];
  return setEnabled(objs.map(o => o.id), !lead.enabled); // the primary object decides; the rest follow
}
export const setStyle = (ids, style) => sendOps(ids.map(id => ({ op: "set", id, style })));
export const setLabel = (id, label) => sendOps([{ op: "set", id, label }]);
export const setCls = (id, cls) => sendOps([{ op: "set", id, cls }]);
export const setFollow = (id, follow) => sendOps([{ op: "set", id, follow }]);
export const setSpan = (id, n0, n1) => sendOps([{ op: "span", id, n0: Math.max(0, Math.min(n0, n1)), n1: Math.min(S.N - 1, Math.max(n0, n1)) }]);
// A manual key on a tracked (follow-object) region means the tracker went wrong from here on: drop its
// tracker keys ("det"/"prop") after n, up to the next operator ("manual") key, in the same undoable request.
// The box then holds / interpolates from the new key; T re-tracks from it.
export function staleTrackKeys(o, n) {
  if (!o || o.follow !== "object") return [];
  const out = [];
  for (const k of o.keys) {
    if (k[0] <= n) continue;
    if (k[5] === "manual") break;
    out.push(k[0]);
  }
  return out;
}
function putManualKey(o, id, n, box) {
  const drop = staleTrackKeys(o, n);
  const ops = [{ op: "key", id, key: newKey(n, box) }, ...drop.map(m => ({ op: "del_key", id, n: m }))];
  const p = sendOps(ops, drop.length ? { note: "manual key; clear tracking after" } : {});
  if (drop.length) p.then(r => { if (r) toast(`Cleared ${drop.length} tracked keyframe(s) after frame ${n}; press T to re-track from here`, "info", 5000); });
  return p;
}
export const commitBox = (id, n, box) => putManualKey(objById(id), id, n, box);
export function addKeyHere(o, n = S.frame) {
  const r = curRaw(o, n); if (!r) { toast("Frame is outside this object's span", "warn"); return; }
  return putManualKey(o, o.id, n, r.slice(0, 4));
}
export const delKey = (id, n) => sendOps([{ op: "del_key", id, n }]);
export const deleteObject = id => sendOps([{ op: "delete", id }]);
export async function splitAt(o, n = S.frame) {
  const [s0, s1] = spanOf(o);
  if (!(s0 < n && n <= s1)) { toast("Split point must be inside the span (after its first frame)", "warn"); return; }
  return sendOps([{ op: "split", id: o.id, n, new_id: nextMId() }]);
}
export const setAudio = audio => sendOps([{ op: "audio", audio }]);
export const setRender = render => sendOps([{ op: "render", render }]);

// ---------------------------------------------------------------- regions (brush) and tracking
export function defaultSpan(n) {
  const cuts = S.motion ? S.motion.cuts : [];
  return shotBounds(n, S.N, cuts);
}

async function putAndSelect(obj, note) {
  const resp = await sendOps([{ op: "put", object: obj }], { note });
  if (!resp) return null;
  const id = objById(obj.id) ? obj.id : (resp.changed || []).find(c => objById(c)) || null;
  if (id) select(id);
  return id;
}

// Draw-a-box result -> new region. follow: none | scene | object
export async function createRegion(n, box, { follow = "none", cls = "region", n0, n1, style = null } = {}) {
  box = box.map(v => Math.round(v * 100) / 100);
  const [d0, d1] = defaultSpan(n);
  n0 = n0 ?? d0; n1 = n1 ?? d1;
  try {
    let obj;
    if (follow === "scene") {
      if (!S.hasMotion) { toast("Motion analysis was skipped for this video: no follow-scene", "warn"); follow = "none"; }
      else obj = (await api.followScene(S.jid, { n, box, n0, n1, cls, ...(style ? { style } : {}) })).object;
    }
    if (follow === "object") {
      S.busy++; emit("busy"); toast("Tracking...", "info", 12000);
      try {
        const r = await api.followObject(S.jid, { n, box, direction: "both", max_s: 10, cls });
        obj = r.object; noteStops(r);
      } finally { S.busy--; emit("busy"); }
    }
    if (!obj) obj = { id: nextMId(), cls, origin: "manual", enabled: true, style, keys: [newKey(n, box)], span: [n0, n1], follow: "none", flags: [], label: "", track: null };
    if (style) obj.style = style;
    return await putAndSelect(obj, "region");
  } catch (e) { toast("Could not create region: " + (e.detail || e.message), "err", 7000); return null; }
}

function noteStops(r) {
  const st = Object.entries(r.stopped || {}).map(([k, v]) => `${k}: ${v}`).join(", ");
  toast(`Tracked${st ? " (" + st + ")" : ""}${r.lost && r.lost.length ? "; lost at " + r.lost.join(", ") : ""}`, r.lost && r.lost.length ? "warn" : "ok", 5000);
}

// T: run the tracker from the current frame's box of the selected object; the result becomes ordinary editable keys.
export async function followObjectFor(o, n = S.frame) {
  const r0 = curRaw(o, n);
  if (!r0) { toast("Move to a frame inside the object's span first", "warn"); return; }
  S.busy++; emit("busy"); toast("Tracking...", "info", 12000);
  try {
    const r = await api.followObject(S.jid, { n, box: r0.slice(0, 4), direction: "both", max_s: 10, cls: o.cls === "region" ? "region" : o.cls });
    noteStops(r);
    const keys = r.object.keys.map(k => k.slice());
    const rmin = keys[0][0], rmax = keys[keys.length - 1][0];
    const kept = o.keys.filter(k => k[0] < rmin || k[0] > rmax).map(k => k.slice());
    const merged = [...kept, ...keys].sort((a, b) => a[0] - b[0]);
    const [s0, s1] = spanOf(o);
    const manualLike = o.origin !== "detector";
    const obj = { ...structuredClone(o), keys: merged, span: o.span ? [Math.min(s0, rmin), Math.max(s1, rmax)] : null,
      follow: manualLike ? "object" : o.follow, origin: manualLike ? (o.origin === "manual" ? "follow_object" : o.origin) : o.origin };
    await sendOps([{ op: "put", object: obj }], { note: "follow-object" });
  } catch (e) { toast("Tracking failed: " + (e.detail || e.message), "err", 7000); }
  finally { S.busy--; emit("busy"); }
}

// R on a possible-face candidate: new face region, tracked both ways (falls back to a single-frame region)
export async function redactCandidate(n, box) {
  const id = await createRegion(n, box, { follow: "object", cls: "face" });
  if (id) return id;
  return createRegion(n, box, { follow: "none", cls: "face", n0: n, n1: n });
}

export const keyOf = keyAt;

// Restore a downloaded plan.json: one undoable request (replace all objects + render/audio settings).
// Refuses a plan made for a different video (size / frame count / fps must match).
export async function importPlan(text) {
  let p;
  try { p = JSON.parse(text); } catch (e) { toast("Not a JSON file", "err"); return null; }
  if (!p || p.schema !== S.plan.schema || !Array.isArray(p.objects) || !p.video) { toast("Not a videoredact plan file", "err", 6000); return null; }
  const a = p.video, b = S.plan.video;
  if (a.width !== b.width || a.height !== b.height || a.n_frames !== b.n_frames || String(a.fps) !== String(b.fps)) {
    toast(`This plan is for a different video (${a.width}x${a.height}, ${a.n_frames} frames); this job is ${b.width}x${b.height}, ${b.n_frames} frames`, "err", 8000);
    return null;
  }
  const ops = [...S.plan.objects.map(o => ({ op: "delete", id: o.id })), ...p.objects.map(o => ({ op: "put", object: o }))];
  if (p.render) ops.push({ op: "render", render: p.render });
  if (p.audio) ops.push({ op: "audio", audio: p.audio });
  const resp = await sendOps(ops, { note: `import plan (rev ${p.rev ?? "?"})` });
  if (resp) toast(`Imported ${p.objects.length} object(s) from plan rev ${p.rev ?? "?"} (undo with Z)`, "ok", 5000);
  return resp;
}
