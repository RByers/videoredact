// Review screen state, event bus and derived helpers shared by review.js / timeline.js / panels.js / edits.js.
import { rawBox, materialiseObject, spanOf } from "./materialize.js";

export const CLS_COL = { face: "#ff6b6b", head: "#ff9f5a", plate: "#ffd24a", text: "#7ddc6f", region: "#e07bff" };
export const col = o => CLS_COL[o.cls] || "#bbb";
export const PRIO_RANK = { P0: 0, P1: 1, P2: 2, P3: 3 };

export const S = {};
const bus = new Map();
export function on(name, fn) { if (!bus.has(name)) bus.set(name, new Set()); bus.get(name).add(fn); return () => bus.get(name).delete(fn); }
export function emit(name, d) { for (const f of bus.get(name) || []) { try { f(d); } catch (e) { console.error(name, e); } } }
export function resetState(jid) {
  for (const k of Object.keys(S)) delete S[k];
  Object.assign(S, {
    jid, job: null, index: null, plan: null, ctx: null, hasMotion: false, motion: null, items: [], F: 30, N: 1, W: 1, H: 1,
    frame: 0, sel: new Set(), primary: null, mode: "outline", tool: null, layers: { cand: false, dilated: true },
    cand: { loaded: false, loading: false, frames: new Map(), uncovered: [], none: false }, sort: "risk", filter: { cls: "all", text: "", state: "all", smin: 0, smax: 1 },
    drag: null, rev: 0, canUndo: true, canRedo: true, busy: 0, rendered: false, objIndex: new Map(), spans: [],
    verify: null, verifyCurrent: false, pendingFlash: null,
  });
  for (const k of bus.keys()) bus.get(k).clear();
}

// ---- derived data -----------------------------------------------------------------------------
export function setPlan(plan) {
  S.plan = plan; S.rev = plan.rev;
  S.objIndex = new Map(plan.objects.map(o => [o.id, o]));
  S.spans = plan.objects.map(o => spanOf(o));
  emit("plan");
}
export const objById = id => S.objIndex.get(id);
export const primary = () => S.primary ? objById(S.primary) : null;
export const selected = () => [...S.sel].map(objById).filter(Boolean);
export const frameOf = n => Math.max(0, Math.min(S.N - 1, n));

export function itemsFor(oid) { return S.items.filter(i => i.obj === oid); }
// review risk of one object: lower sorts first. P0..P3 from review items; manual / follow-object regions are P1 (ARCH 10).
export function riskOf(o) {
  let rank = 4.5;
  for (const it of itemsFor(o.id)) if (!it.resolution) rank = Math.min(rank, PRIO_RANK[it.prio] ?? 4);
  if (o.origin === "manual" || o.origin === "follow_object" || o.origin === "follow_scene") rank = Math.min(rank, 1.5);
  const fl = o.flags || [];
  if (fl.some(f => f.startsWith("long_gap"))) rank = Math.min(rank, 1);
  if (fl.includes("edge_start") || fl.includes("edge_end")) rank = Math.min(rank, 1.2);
  if (fl.includes("low_score")) rank = Math.min(rank, 3);
  if (fl.includes("no_face_head")) rank = Math.min(rank, 3);
  return rank * 100 - fl.length;
}
export function sortedObjects() {
  const a = S.plan.objects.slice();
  const start = o => spanOf(o)[0];
  if (S.sort === "time") a.sort((x, y) => start(x) - start(y) || (x.id < y.id ? -1 : 1));
  else a.sort((x, y) => riskOf(x) - riskOf(y) || start(x) - start(y));
  return a;
}
// Best detector score of an object (max over its "det" keys); null for manual / follow regions, which have none.
export function scoreOf(o) {
  if (o.origin !== "detector") return null;
  let m = null;
  for (const k of o.keys) if (k[5] === "det" && (m == null || k[6] > m)) m = k[6];
  return m;
}
export const scoreFilterOn = f => f.smin > 0 || f.smax < 1;
// Score range filter. While it is narrowed, objects without a detector score (manual regions) are hidden too,
// so "All shown: don't redact" on a score band only ever touches detections.
export function passesScore(o, f) {
  if (!scoreFilterOn(f)) return true;
  const s = scoreOf(o);
  return s != null && s >= f.smin && s <= f.smax;
}
// The one way to change the object filter. The objects list and the timeline both list visibleObjects() and both
// re-render on "view", so routing every filter change through here keeps the two panes showing the same objects.
export function setFilter(patch) { Object.assign(S.filter, patch); emit("view"); }
export const filterOn = (f = S.filter) => f.cls !== "all" || f.state !== "all" || !!f.text.trim() || scoreFilterOn(f);
export function passesFilter(o, f = S.filter) {
  const t = f.text.trim().toLowerCase();
  return (f.cls === "all" || o.cls === f.cls) &&
    (f.state === "all" || (f.state === "on" ? o.enabled : !o.enabled)) && passesScore(o, f) &&
    (!t || (o.id + " " + (o.label || "") + " " + o.cls).toLowerCase().includes(t));
}
export function visibleObjects() { return sortedObjects().filter(o => passesFilter(o)); }

// Raw (undilated, editable) box of o at frame n, honouring an in-flight drag. -> [x0,y0,x1,y1,kind,mm] | null
export function curRaw(o, n) {
  if (S.drag && S.drag.id === o.id && S.drag.n === n) return [...S.drag.box, "manual", 0];
  return rawBox(o, n, S.ctx);
}
export function curMat(o, n) {
  if (S.drag && S.drag.id === o.id && S.drag.n === n) {
    const tmp = { ...o, keys: [[n, ...S.drag.box, "manual", 0]], span: [n, n], follow: "none" };
    return materialiseObject(S.plan, tmp, n, null);
  }
  return materialiseObject(S.plan, o, n, S.ctx);
}
export const keyAt = (o, n) => o.keys.find(k => k[0] === n) || null;
export function nextKey(o, n, dir) {
  const pts = [...new Set([...spanOf(o), ...o.keys.map(k => k[0])])].sort((a, b) => a - b);
  return dir > 0 ? pts.find(p => p > n) : [...pts].reverse().find(p => p < n);
}
export function nextMId() {
  let k = 0;
  for (const o of S.plan.objects) { const m = /^m(\d+)$/.exec(o.id); if (m) k = Math.max(k, +m[1]); }
  return "m" + (k + 1);
}
export const newKey = (n, box, kind = "manual") => [n, +box[0], +box[1], +box[2], +box[3], kind, 0.0];
