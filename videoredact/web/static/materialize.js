// JS mirror of common/plan.py materialise (CONTRACTS.md 5.2) and common/paint.py cell_grid (5.3).
// Line-by-line port; golden vectors: tests/golden/materialize_vectors.json (tests/web/materialize.test.mjs and
// selftest.html?golden=1). Plain functions on JSON-shaped plan/motion data. No DOM access (runs under node).
export const MEASURED = ["det", "manual", "prop"];
const DEFAULT_GEOMETRY = { margin_pct: 0.0, margin_up_pct: 0.0, min_margin_px: 8.0 };
const MIN_CONF = 0.3;
const IDENT = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0];
export const LAG_FRAMES = 8; // motion margin covers at most this many frames of the key-to-key speed

export function compose(A, B) { // A after B; operation order is normative
  return [A[0] * B[0] + A[1] * B[3], A[0] * B[1] + A[1] * B[4], A[0] * B[2] + A[1] * B[5] + A[2],
    A[3] * B[0] + A[4] * B[3], A[3] * B[1] + A[4] * B[4], A[3] * B[2] + A[4] * B[5] + A[5]];
}
export function invert(A) {
  const det = A[0] * A[4] - A[1] * A[3];
  return [A[4] / det, -A[1] / det, (A[1] * A[5] - A[2] * A[4]) / det,
    -A[3] / det, A[0] / det, (A[2] * A[3] - A[0] * A[5]) / det];
}

export class MotionCtx {
  constructor(mag, T, conf, cuts) {
    this.mag = mag ? Array.from(mag) : [];
    this.C = null;
    this.bad = [];
    if (T && T.length) {
      const cutset = new Set(cuts || []);
      const C = [IDENT], bad = [0];
      for (let m = 1; m < T.length; m++) {
        C.push(compose(T[m], C[C.length - 1]));
        bad.push(bad[bad.length - 1] + ((cutset.has(m) || (conf && conf[m] < MIN_CONF)) ? 1 : 0));
      }
      this.C = C; this.bad = bad;
    }
  }
  reliable(p, q) {
    const lo = Math.min(p, q), hi = Math.max(p, q);
    return this.C !== null && 0 <= lo && hi < this.C.length && this.bad[hi] - this.bad[lo] === 0;
  }
  warp(k, p, q) { // bounding box of key k's box (frame p) carried by scene motion to frame q
    const M = compose(this.C[q], invert(this.C[p]));
    const xs = [], ys = [];
    for (const [x, y] of [[k[1], k[2]], [k[3], k[2]], [k[1], k[4]], [k[3], k[4]]]) {
      xs.push(M[0] * x + M[1] * y + M[2]);
      ys.push(M[3] * x + M[4] * y + M[5]);
    }
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  }
  get hasScene() { return this.C !== null; }
}

export function motionContext(motion) { // motion.json dict (T optional) or null
  if (!motion) return null;
  return new MotionCtx(motion.mag || [], motion.T || null, motion.conf || null, motion.cuts || []);
}

export function shotBounds(n, nFrames, cuts) { // [first, last] of the shot containing n
  const cs = Array.from(cuts || []).sort((a, b) => a - b);
  let i = 0; while (i < cs.length && cs[i] <= n) i++; // bisect_right
  return [i > 0 ? cs[i - 1] : 0, i < cs.length ? cs[i] - 1 : nFrames - 1];
}

function bisectRight(ns, n) { let lo = 0, hi = ns.length; while (lo < hi) { const m = (lo + hi) >> 1; if (n < ns[m]) hi = m; else lo = m + 1; } return lo; }

function magMargin(a, b, mag) {
  const dc = Math.max(Math.abs((b[1] + b[3]) - (a[1] + a[3])), Math.abs((b[2] + b[4]) - (a[2] + a[4]))) / 2.0;
  let gm = 0.0;
  for (let m = a[0] + 1; m <= Math.min(b[0], mag.length - 1); m++) gm = Math.max(gm, mag[m]);
  return lag(dc, a, b) + gm;
}

// half of a key-to-key displacement d, capped at LAG_FRAMES frames of the average speed d / (b.n - a.n)
function lag(d, a, b) { return 0.5 * d * Math.min(1.0, 2.0 * LAG_FRAMES / Math.max(1, b[0] - a[0])); }

// motion-margin weight at fraction t between keys a and b: 0 at measured keys, 1 at non-measured, parabolic between
function ramp(a, b, t) {
  if (a[5] === "prop" || b[5] === "prop") return 0.0; // tracker-measured gap, compacted to <= 1 px
  const ma = MEASURED.includes(a[5]), mb = MEASURED.includes(b[5]);
  if (ma && mb) return 4.0 * t * (1.0 - t);
  if (ma) return t * (2.0 - t);
  if (mb) return 1.0 - t * t;
  return 1.0;
}

// raw undilated box at n -> [x0,y0,x1,y1,kind,mm] or null outside the span
export function rawBox(obj, n, ctx) {
  const keys = obj.keys;
  if (!keys || !keys.length) return null;
  const sp = obj.span || [keys[0][0], keys[keys.length - 1][0]];
  if (n < sp[0] || n > sp[1]) return null;
  const mag = ctx ? ctx.mag : [];
  const scene = obj.follow === "scene" && ctx && ctx.C !== null;
  const ns = keys.map(k => k[0]);
  const i = bisectRight(ns, n) - 1;
  if (i >= 0 && keys[i][0] === n) {
    const k = keys[i];
    const a = i > 0 ? keys[i - 1] : k;
    const b = i + 1 < keys.length ? keys[i + 1] : k;
    const mm = MEASURED.includes(k[5]) ? 0.0 : magMargin(a, b, mag);
    return [k[1], k[2], k[3], k[4], k[5], mm];
  }
  if (i < 0 || i === keys.length - 1) { // before the first / after the last key
    const k = i < 0 ? keys[0] : keys[keys.length - 1];
    if (scene && ctx.reliable(k[0], n)) {
      const w = ctx.warp(k, k[0], n);
      return [w[0], w[1], w[2], w[3], "scene", 0.0];
    }
    return [k[1], k[2], k[3], k[4], "hold", 0.0];
  }
  const a = keys[i], b = keys[i + 1];
  const t = (n - a[0]) / (b[0] - a[0]);
  if (scene && ctx.reliable(a[0], b[0])) {
    const fa = ctx.warp(a, a[0], n), fb = ctx.warp(b, b[0], n);
    const box = [0, 1, 2, 3].map(j => fa[j] + t * (fb[j] - fa[j]));
    return [box[0], box[1], box[2], box[3], "scene", ramp(a, b, t) * lag(Math.max(...[0, 1, 2, 3].map(j => Math.abs(fa[j] - fb[j]))), a, b)];
  }
  return [a[1] + t * (b[1] - a[1]), a[2] + t * (b[2] - a[2]), a[3] + t * (b[3] - a[3]),
    a[4] + t * (b[4] - a[4]), "interp", ramp(a, b, t) * magMargin(a, b, mag)];
}

export function boxAt(obj, n, ctx) { const r = rawBox(obj, n, ctx); return r === null ? null : r.slice(0, 5); }
export function spanOf(obj) { return obj.span ? [obj.span[0], obj.span[1]] : [obj.keys[0][0], obj.keys[obj.keys.length - 1][0]]; }

export function materialiseObject(plan, obj, n, ctx) { // [X0,Y0,X1,Y1,style,kind] or null (ignores `enabled`)
  const r = rawBox(obj, n, ctx);
  if (r === null) return null;
  const [x0, y0, x1, y1, kind] = r;
  let mm = r[5];
  const w = x1 - x0, h = y1 - y0;
  mm = Math.min(mm, Math.max(w, h));
  const rp = plan.render;
  const g = rp.classes[obj.cls] || DEFAULT_GEOMETRY;
  const s = rp.margin_scale === undefined ? 1.0 : rp.margin_scale;
  const mx = Math.max(g.min_margin_px, s * g.margin_pct * w) + mm;
  const my = Math.max(g.min_margin_px, s * g.margin_pct * h) + mm;
  const up = s * (g.margin_up_pct || 0.0) * h;
  let X0 = 2 * Math.floor((x0 - mx) / 2);
  let Y0 = 2 * Math.floor((y0 - my - up) / 2);
  let X1 = 2 * Math.ceil((x1 + mx) / 2);
  let Y1 = 2 * Math.ceil((y1 + my) / 2);
  const W = plan.video.width, H = plan.video.height;
  X0 = Math.max(0, X0); Y0 = Math.max(0, Y0); X1 = Math.min(W, X1); Y1 = Math.min(H, Y1);
  if (X1 <= X0 || Y1 <= Y0) return null;
  return [X0 + 0, Y0 + 0, X1 + 0, Y1 + 0, obj.style || rp.style, kind]; // +0 normalises -0
}

// all boxes to paint at frame n, plan order: [x0,y0,x1,y1,style,id]
export function materialise(plan, n, ctx, includeDisabled = false) {
  const out = [];
  for (const o of plan.objects) {
    if (o.enabled === false && !includeDisabled) continue;
    const b = materialiseObject(plan, o, n, ctx);
    if (b !== null) out.push([b[0], b[1], b[2], b[3], b[4], o.id]);
  }
  return out;
}

// Python round(): half to even
export function pyRound(x) {
  const f = Math.floor(x), d = x - f;
  if (d < 0.5) return f;
  if (d > 0.5) return f + 1;
  return f % 2 === 0 ? f : f + 1;
}
// pixelation grid is anchored to the frame (multiples of blockPx); a box's painted cells are the box edges plus every
// grid line strictly inside it
function gridSeg(a0, a1, b) { const e = [a0]; for (let v = (Math.floor(a0 / b) + 1) * b; v < a1; v += b) e.push(v); e.push(a1); return e; }
export function cellGrid(x0, y0, x1, y1, blockPx) { // [xs, ys] luma edges of the painted (flat) cells
  return [gridSeg(x0, x1, blockPx), gridSeg(y0, y1, blockPx)];
}
