// REST client (CONTRACTS.md 9) and the SSE hub. Every call returns parsed JSON (or text); errors throw ApiError.
export class ApiError extends Error {
  constructor(status, body) {
    super(`${status} ${body && body.error || ""} ${body && body.detail || ""}`.trim());
    this.status = status; this.body = body || {}; this.code = this.body.error; this.detail = this.body.detail;
  }
}
async function call(method, path, body, opts = {}) {
  const init = { method, headers: {}, cache: "no-store" };
  if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
  const r = await fetch(path, init);
  if (r.status === 204) return null;
  const ct = r.headers.get("Content-Type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new ApiError(r.status, typeof data === "object" ? data : { error: "http", detail: data });
  if (opts.headers) return { data, headers: r.headers };
  return data;
}
const get = (p, o) => call("GET", p, undefined, o);
const post = (p, b) => call("POST", p, b === undefined ? {} : b);
const qs = o => { const p = new URLSearchParams(); for (const [k, v] of Object.entries(o || {})) if (v !== undefined && v !== null && v !== "") p.set(k, v); const s = p.toString(); return s ? "?" + s : ""; };

export const api = {
  health: () => get("/api/health"),
  licenses: () => get("/api/licenses"),
  presets: () => get("/api/presets"),
  hygiene: () => get("/api/hygiene"),
  volumes: () => get("/api/volumes"),
  files: (root, depth = 3) => get("/api/files" + qs({ root, depth })),
  sourceUrl: path => "/api/source" + qs({ path }),
  probe: paths => post("/api/probe", { paths }),
  estimate: (paths, settings, start_at) => post("/api/estimate", { paths, settings, ...(start_at ? { start_at } : {}) }),
  calibration: () => get("/api/calibration"),
  createBatch: (name, paths, settings, start = true) => post("/api/batches", { name, paths, settings, start }),
  batches: () => get("/api/batches"),
  batch: id => get(`/api/batches/${id}`),
  cancelBatch: id => post(`/api/batches/${id}/cancel`),
  deleteBatch: id => call("DELETE", `/api/batches/${id}?confirm=${id}`),
  jobs: (batch, status) => get("/api/jobs" + qs({ batch, status })),
  job: id => get(`/api/jobs/${id}`),
  run: (id, stages, force = false, args = {}) => post(`/api/jobs/${id}/run`, { stages, force, args }),
  cancel: id => post(`/api/jobs/${id}/cancel`),
  retry: (id, stage) => post(`/api/jobs/${id}/retry`, stage ? { stage } : {}),
  purge: id => call("DELETE", `/api/jobs/${id}?confirm=${id}`),
  log: (id, stage, tail = 200) => get(`/api/jobs/${id}/log/${stage}?tail=${tail}`),
  index: id => get(`/api/jobs/${id}/index`),
  motion: id => get(`/api/jobs/${id}/motion`),
  plan: id => get(`/api/jobs/${id}/plan`),
  planH: id => get(`/api/jobs/${id}/plan`, { headers: true }), // -> {data, headers} (X-Can-Undo / X-Can-Redo)
  ops: (id, base_rev, ops, actor_note = "") => post(`/api/jobs/${id}/plan/ops`, { base_rev, ops, actor_note }),
  undo: (id, base_rev) => post(`/api/jobs/${id}/plan/undo`, { base_rev }),
  redo: (id, base_rev) => post(`/api/jobs/${id}/plan/redo`, { base_rev }),
  detections: (id, from, to, min = 0.1, max = 1) => get(`/api/jobs/${id}/detections` + qs({ from, to, min, max })),
  followScene: (id, body) => post(`/api/jobs/${id}/follow-scene`, body),
  followObject: (id, body) => post(`/api/jobs/${id}/follow-object`, body),
  review: id => get(`/api/jobs/${id}/review`),
  visit: (id, item_id, resolution, reason = "") => post(`/api/jobs/${id}/review/visit`, { item_id, ...(resolution ? { resolution } : {}), reason }),
  verify: id => get(`/api/jobs/${id}/verify`, { headers: true }), // -> {data, headers}
  exportJob: (id, dest_dir, name = "", include_report = false, override_verify = false) => post(`/api/jobs/${id}/export`, { dest_dir, name, include_report, override_verify }),
  audit: id => get(`/api/jobs/${id}/audit`),
  proxyUrl: id => `/api/jobs/${id}/proxy.mp4`,
  renderUrl: id => `/api/jobs/${id}/render.mp4`,
  frameUrl: (id, n, mode = "final", extra = {}) => `/api/jobs/${id}/frame/${n}.png` + qs({ mode, ...extra }),
  // b: the box shown (cache key only; the server derives the box from the plan) so an edited box gets a new URL
  prefetchThumbs: id => post(`/api/jobs/${id}/thumbs`),
  thumbUrl: (id, oid, n, b) => `/api/jobs/${id}/thumb/${oid}.jpg` + qs({ n, b }),
};

// ---- SSE hub with polling fallback. subscribe(kind, fn) -> unsubscribe.
// kinds: progress job batch batch_deleted worker bench status
const subs = new Map();
let es = null, pollTimer = 0, connected = false;
export function subscribe(kind, fn) {
  if (!subs.has(kind)) subs.set(kind, new Set());
  subs.get(kind).add(fn);
  start();
  return () => subs.get(kind).delete(fn);
}
const fire = (k, d) => { for (const f of subs.get(k) || []) { try { f(d); } catch (e) { console.error(e); } } };
function start() {
  if (es || pollTimer) return;
  if (!window.EventSource) { poll(); return; }
  es = new EventSource("/api/events");
  for (const k of ["progress", "job", "batch", "batch_deleted", "worker", "bench"]) es.addEventListener(k, ev => { try { fire(k, JSON.parse(ev.data)); } catch (e) { console.error(e); } });
  es.onopen = () => { connected = true; fire("status", { sse: true }); };
  es.onerror = () => { if (connected) fire("status", { sse: false }); connected = false; /* EventSource retries by itself */ };
}
async function poll() {
  const tick = async () => {
    try {
      const r = await get("/api/progress");
      for (const j of r.jobs) fire("job", j);
      for (const p of r.progress) fire("progress", p);
      fire("worker", r.worker);
    } catch (e) { /* ignore */ }
    pollTimer = setTimeout(tick, 2000);
  };
  tick();
}
