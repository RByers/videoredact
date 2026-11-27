# Frozen contracts (M0)

Status: frozen 2026-11-21 for the four parallel workstreams. Code is authoritative where it is more precise:
`videoredact/contracts/models.py` (documents), `videoredact/contracts/api.py` (REST bodies), `videoredact/common/*`
(shared helpers), stage stubs in each workstream package. Design rationale: `ARCHITECTURE.md`.

## 0. Rules for every workstream
1. **Ownership is by path; never edit a file another stream owns** (§1). `videoredact/contracts/**`, `videoredact/common/**`,
   `videoredact/cli.py`, `bin/`, `pyproject.toml`, `licenses.json`, `tests/{conftest.py,fixtures,golden,unit}/**`
   (M0 files) are **frozen**: import them, do not edit them. Need a change? Put a local helper in your own package and
   list the request in your final report; the integration stream merges contract changes.
2. Stage packages talk to each other only through files in the job directory (§2) and the signatures in §7/§8.
   Allowed imports: own package(s) of the same stream + `common` + `contracts`; `verify` never imports `render`;
   only `pipeline`/`server`/`cli` import other streams (enforced by `tests/unit/test_repo_rules.py`).
3. Tests: `VIDEOREDACT_ROOT=<install root> <root>/.venv/bin/python -m pytest` from the repo root (install root holds
   `.venv/`, `vendor/bin/{ffmpeg,ffprobe,exiftool}`, `models/`). Put your tests in `tests/<stream>/` (`tests/detect`,
   `tests/render`, `tests/server`, `tests/web`). Tests never touch `~/RedactWork` (conftest sets `VIDEOREDACT_WORK`)
   and never open non-loopback sockets (conftest guard). Use the `fixture_job` pytest fixture or
   `tests/fixtures/make_fixture_job.py WORK [--render]` (§11). No video, model or other large file is ever committed.
4. Every on-disk JSON document has `"schema": "videoredact.<doc>/<major>"` and validates with
   `videoredact.contracts.validate_file(path)`. Write files only with `common.jsonio.atomic_write_json`/`write_jsonl_gz`
   (temp + rename): readers (server, UI) re-read them while the worker writes. Each atomic write is also a change
   notification (`common.notify`): it wakes in-process waiters at once and crosses the server <-> worker pipes, so
   SSE and the idle worker react immediately; the 1 s re-scan is only a fallback. Tests wait with
   `notify.wait_for(pred, timeout)` (or on the notify pipe of a worker subprocess), never with sleeps or polling.

## 1. Workstreams and file ownership
| Stream | Owns (code + its tests) | Produces |
|---|---|---|
| WS-DETECT | `videoredact/{detect,track,motion,bench}/**`, `tests/detect/**` | `motion.json`, `detect/*`, `tracks.json`, `plan.json` (rev 0), `review.json`, `calibration.json`; `follow_object` |
| WS-RENDER | `videoredact/{ingest,render,verify,export}/**`, `tests/render/**` | `source/`, `probe.json`, `index.json`, `proxy.mp4`, `render/*`, `verify/report.json`, `export/manifest.json` + the copy on the stick; `preview_frame`, `hygiene_audit` |
| WS-SERVER | `videoredact/{server,pipeline}/**`, `tests/server/**` | `job.json`, `batches/*.json`, `progress.json`, `plan.json` rev ≥ 1 (via ops), `plan.ops.jsonl`, `review_state.json`, `worker.json`, `history.jsonl`; REST + SSE |
| WS-WEB | `videoredact/web/static/**`, `tests/web/**` | the browser app (vanilla ES modules, no build, no CDN) |
| Integration (later) | `scripts/deploy_to_usb.sh`, `README.md`, `tests/e2e/**`, contract changes | |
Ingest is in WS-RENDER (media I/O, encoders). M0 ships a minimal working `pipeline.run_stage`; WS-SERVER owns and extends it.

## 2. Work root and job directory
Work root `W` = `$VIDEOREDACT_WORK` or `~/RedactWork` (`common.paths.work_root()`; internal disk; `.metadata_never_index`).
```
W/calibration.json      Calibration (bench)            W/history.jsonl   per finished stage: est vs actual seconds
W/worker.json           {pid, started, heartbeat, current: {job_id, stage}|null}   (worker, every 5 s)
W/queue.lock            fcntl lock held while claiming a stage
W/batches/<bid>.json    BatchDoc                        bid = b_YYYYMMDD_HHMMSS_xxxx
W/jobs/<jid>/           jid = j_ + 10 hex (random; no source name in any path)
  job.json        JobDoc (server/pipeline only, via common.jobs.update_job under .job.lock)
  progress.json   ProgressDoc of the running stage (pipeline)       CANCEL   flag file: cancel the running stage
  source/src.<ext> read-only copy (0444)   probe.json  ffprobe JSON   index.json IndexDoc   proxy.mp4   (ingest)
  motion.json     MotionDoc (motion)       detect/meta.json + detect/<detector>.jsonl.gz (detect)
  tracks.json     TracksDoc (track)        plan.json PlanDoc + review.json ReviewDoc (plan stage, rev 0)
  plan.ops.jsonl  {rev, t, actor, ops, inverse, undone_of?} per accepted edit request (server)
  review_state.json ReviewState (server)   thumbs/<hash>.jpg object thumbnails (plan stage: every object's default; server: ones edits need; key/crop in common/thumbs.py)   render/out.mp4 + render/meta.json (render)
  verify/report.json VerifyReport (verify)  export/manifest.json (export)   audit.jsonl (common.log.audit_append)
  logs/<stage>.log (pipeline + stage loggers via common.log.stage_logger)   tmp/ (stage scratch; TMPDIR for children)
```
Paths: always via `common.paths.JobPaths` (`job.plan`, `job.detections("scrfd10g")`, `job.source()`, ...).

## 3. Job / batch state machine and queue
Stages (fixed order): `ingest → motion, detect → track → plan` (**overnight**, queued by a batch), then
`render → verify → export` (**interactive**, queued from the review UI, priority 10). Dependencies `STAGE_DEPS`:
motion←ingest, detect←ingest, track←{detect, motion}, plan←track, render←plan, verify←render, export←verify.

**Stage switches (decision 11)**: `settings.detect.enabled = false` creates `detect` and `track` in state `skipped`;
`settings.motion.enabled = false` creates `motion` as `skipped` (`common.jobs.create_job`, `presets.stage_enabled`).
`skipped` is a satisfied dependency (`SATISFIED = (done, skipped)`, checked transitively), costs 0 in the ETA and is
never `failed`. With both off a job runs ingest (copy, index, proxy) + plan (empty plan) and goes straight to
review: the fully manual flow. Every consumer must tolerate missing `detect/`, `tracks.json`, `motion.json`.
Stage state (`StageState.state`): `pending → queued → running → done | failed | cancelled`, or `skipped` from
creation; `done → stale` when an
upstream stage re-runs or the plan changes (plan ops make done render/verify/export stale); `failed|cancelled|stale →
queued` on retry/re-run. **The queue is the set of `queued` stages in all job.json files** (no separate queue file).

Worker (single process, `python -m videoredact worker`, spawned by `serve`): on start `recover()` turns `running`
stages whose `worker_pid` is dead into `queued` (resume after crash/reboot); loop: under `W/queue.lock` pick the
runnable queued stage (all deps `done`) with highest `priority`, then oldest `queued_at`, then batch order; call
`pipeline.run_stage(job, stage, actor="worker", **StageState.args)`; heartbeat `W/worker.json` every 5 s.
Cancel = server writes `jobs/<jid>/CANCEL` (running stage sees it via `FileCancel` within 1 s, raises `Cancelled`)
and sets the job's queued stages to `cancelled`. Retry = failed/cancelled stage and all its downstream → `queued`.
Stages must be **restartable**: outputs appear only by atomic rename; a stage may checkpoint in `tmp/` or
`<output>.part` and resume (detect should, it is the long one).

Job status (`contracts.models.derive_status`, normative, stored in `job.json.status`): any failed → `failed`; any
cancelled → `cancelled`; a running stage → `processing` (overnight) / `rendering` (interactive); export done →
`exported`; verify done and report pass → `verified`; interactive stage queued → `rendering`; all overnight done →
`review` (all overnight `done` or `skipped`); some overnight done → `processing`; else `queued`. Batch `state`: `running` until every job's overnight
stages are done/failed/cancelled → `done`; `cancelled` if cancelled.

## 4. Frame identity, coordinates, video helpers (`common.video`)
- `n` = 0-based index of frames emitted by PyAV's decoder for video stream 0; `index.pts[n]` in `index.time_base`.
  Every decoding stage asserts its frame count == `index.n_frames` (else `IntegrityError`, exit 5).
- Coordinates: **display space** = rotation applied (`np.rot90(plane, r // 90)`, ffmpeg display-matrix convention),
  SAR-corrected to square pixels, size `index.width × index.height` (even). Floats, `x1/y1` exclusive.
  `to_display_bgr(frame, index)` gives detector input; `display_box_to_planes(box, index, w, h)` maps to rotated luma planes.
- `FrameReader(source, index).get(n)` = random access by seeking to the keyframe ≤ n and matching pts.
- Proxy: CFR, proxy frame n shown at `n / proxy.fps`; the UI seeks to `(n + 0.5) / fps` and reads `n = round(mediaTime · fps)`
  from `requestVideoFrameCallback` (PUI: seeking to `n/fps` lands on n−1 in 32-68 %).
- `quick_probe(path) → FileProbe` (ffprobe only, ~50 ms): settings screen + ETA.

## 5. Documents
### 5.1 tracks.json (`TracksDoc`) — machine output, immutable per run
`objects[]`: `{id:"t17", cls, origin:"detector", keys, max_score, n_det, flags[], risk}`. **Key** =
`[n, x0, y0, x1, y1, kind, score]`, kinds `det` (detector box), `pad` (explicit extrapolated/held box written by the
tracker), `manual` (operator-drawn), `prop` (written by follow-object / tracker propagation). Keys sorted by unique n;
span = `[keys[0].n, keys[-1].n]` (contiguous; a gap = two objects). Boxes are **undilated** detector geometry.
`cls` ∈ face | head | plate | text | region. Flags: `long_gap:a-b`, `edge_start`, `edge_end`, `low_score`, `no_face_head`.

### 5.2 plan.json (`PlanDoc`) and the normative materialisation rule
`{rev, video:{width,height,n_frames,fps}, render:{style, block_px, margin_scale, classes:{cls:{margin_pct,
margin_up_pct, min_margin_px}}}, audio:{mode:"keep"|"drop", mute:[[t0,t1]...]}, objects:[{id, cls, origin, enabled,
style|null, keys, span|null, follow, flags, label, track}], source:{tracks, settings}}`. Draft plan: rev 0, every
object enabled (R-07), render params from `presets.default_render_params(settings)`; with detect skipped:
`common.plan.empty_plan(...)`. Default geometry (`presets.GEOMETRY`): face 25 % each side + 15 % of h upward, head
10 %, plate 15 %, text 10 %, region 0; min margin 8 px for all.

**Objects and manual regions (decision 12).** An object is a keyframed track: `keys` (≥ 1, sorted, unique n) and an
explicit `span [start, end]` (null = `[keys[0].n, keys[-1].n]`, the detector-track case). Operator keyframes have
kind `manual`; placing the box on several frames builds a **motion path** (works without any motion data).
`follow`: `none` = keyframes only (linear between keys, held before the first / after the last key inside the
span); `scene` = keyframes composed with the precomputed global motion (offered only when `motion.json` exists;
without it the object behaves like `none`); `object` = the on-demand tracker result stored as ordinary `prop` keys
(editable; materialises like `none`). **Operator keyframes always win**: at a key frame the key box is used as is;
motion only fills the frames between and around keys.

**Motion context** (`common.plan.motion_context(motion_doc_or_None) → MotionCtx`): `C[0] = I`, `C[m] = T[m] ∘
C[m−1]` (`compose(A, B)` = A after B; the formula in code is normative for the JS mirror); `bad[m]` = prefix count
of frames that are in `cuts` or have `conf < 0.3`; `reliable(p, q)` ⇔ T present and `bad[max(p,q)] − bad[min(p,q)]
= 0`; `warp(key, p, q)` = bounding box of the key box's 4 corners mapped by `C[q] ∘ invert(C[p])`.

**Materialise** (`common.plan.materialise(plan, n, motion)` / `materialise_all(plan, motion)`; the JS mirror must
reproduce `tests/golden/materialize_vectors.json` exactly):
```
for obj in plan.objects in order, skipping enabled == false:
  [s0, s1] = obj.span or [keys[0].n, keys[-1].n];  skip if n outside;  scene = obj.follow == "scene" and ctx has T
  i = last key with key.n <= n
  if keys[i].n == n:  box = key, kind = key.kind; a, b = neighbour keys (or the key itself)
                      mm = 0 if kind in {det, manual, prop} else MAG(a, b)
  elif n < keys[0].n or n > keys[-1].n:  k = nearest end key
                      if scene and reliable(k.n, n): box = warp(k, k.n, n), kind = "scene", mm = 0
                      else: box = k, kind = "hold", mm = 0
  else: a = keys[i], b = keys[i+1], t = (n - a.n) / (b.n - a.n)
        if scene and reliable(a.n, b.n): fa = warp(a, a.n, n); fb = warp(b, b.n, n)
             box = fa + t·(fb - fa) per coordinate, kind = "scene", mm = R·LAG(max_j |fa_j - fb_j|)
        else: box = a + t·(b - a) per coordinate, kind = "interp", mm = R·MAG(a, b)
  MAG(a, b) = LAG(max(|Δcx|, |Δcy|)) + max(mag[a.n+1 .. b.n])   (Δc = centre(b) - centre(a); no mag → 0)
  LAG(d) = 0.5·d·min(1, 2·LAG_FRAMES / (b.n - a.n)), LAG_FRAMES = 8   (at most 8 frames of the average
      key-to-key speed: slow motion over a long gap gets a small margin)
  R = ramp(a, b, t), measured = kind in {det, manual, prop}:  0 if a or b is prop (tracker gap, compacted to 1 px);
      both measured 4t(1-t); only a t(2-t); only b 1-t²;
      neither 1   (0 at a measured key, rising to the full margin mid-gap / at a pad key: no step at keys)
  w = x1 - x0, h = y1 - y0, mm = min(mm, max(w, h))
  g = render.classes[cls] (default {0, 0, 8}), s = render.margin_scale
  mx = max(g.min_margin_px, s·g.margin_pct·w) + mm;  my = max(g.min_margin_px, s·g.margin_pct·h) + mm;  up = s·g.margin_up_pct·h
  X0 = 2·floor((x0-mx)/2); Y0 = 2·floor((y0-my-up)/2); X1 = 2·ceil((x1+mx)/2); Y1 = 2·ceil((y1+my)/2)
  clip to [0, video.width] × [0, video.height]; skip if empty
  emit (X0, Y0, X1, Y1, obj.style or render.style, obj.id)
```
Render, verify (reference) and the server preview call this one function with the same
`motion_context(motion.json or None)`; nothing outside `common` re-implements it (the JS mirror excepted).

### 5.3 Redaction paint (`common.paint.paint_planes`) — render, server preview and verify reference
Input: 4:2:0 planes `[Y, U, V]` (8- or 10-bit), boxes `(x0, y0, x1, y1, style)` in luma-plane pixels (even). Order:
all `pixelate` boxes (plan order), then all `solid` boxes (solid wins overlaps). **pixelate**: the grid is anchored
to the **frame**, not the box: grid lines at multiples of `B = block_px` (from settings `block_pct`: 3% of the shorter side) in luma, at `(k·B)//2` in chroma;
every box pixel = rounded mean of the **source (unpainted)** pixels of the whole grid cell it lies in (clipped to the
frame). A cell's value is independent of the box, so tracking jitter of a box never re-samples its interior (no
shimmer) and overlapping pixelate boxes agree. **solid**: Y = 16 (limited) / 0 (full range), U = V = 128, `<< 2`
for 10-bit. `cell_grid()` gives the painted (flat) cells: box edges + grid lines inside it (verify checks each cell is flat and equals the source mean within codec tolerance; the UI preview mirrors it on the proxy).

### 5.4 Plan edit ops (`common.plan.apply_ops(plan, ops) → (plan, inverse, changed_ids)`)
`put {object, at?}` add/replace whole object · `delete {id}` · `set {id, enabled?, style? ("default" clears),
label?, cls?, follow?}` · `bulk_set {ids, enabled}` · `key {id, key}` insert/replace key at key.n (drag on a frame = a
`manual` key) · `del_key {id, n}` · `span {id, n0, n1}` trim (pins interpolated `pad` keys at the new ends) or extend
(holds the nearest box); with an explicit `span` it moves the span and drops keys outside it ·
`split {id, n, new_id}` (spans split too) · `audio {audio}` · `render {render}`. `inverse` applied to the new
plan restores the old one exactly (undo). The server owns rev, the undo/redo stack and `plan.ops.jsonl`.
New manual object ids: server allocates `m<k>` (k = max existing + 1).

### 5.5 motion.json (`MotionDoc`)
`T[n]` = affine `[a, b, c, d, e, f]` mapping display px of frame n−1 to frame n (`x' = a·x + b·y + c`, `y' = d·x +
e·y + f`), `T[0]` identity; `conf[n]` 0..1 (inlier ratio; < 0.3 unreliable); `mag[n]` median point displacement px
n−1→n; `cuts` = frames that start a new shot (`T`, `conf` there are identity/0; nothing is carried across a cut).

### 5.6 Detections
`detect/<detector_id>.jsonl.gz`, one line per frame the detector **ran** on: `{"n": 12, "d": [[x0, y0, x1, y1, score,
"face"], ...]}` (missing line = not run; empty list = ran, nothing found). Display px, undilated. Faces stored from
score 0.1 (candidates); `detect/meta.json` (`DetectMeta`) lists detectors `{id, model, sha256, classes, provider,
store_threshold, apply_threshold, frames_run, ms_per_frame}`. Detector ids: `scrfd10g`, `rtmo_head`,
`plate_yolov9t`, `vision_text` (new backends = new ids; consumers iterate `meta.detectors`).

### 5.7 Review items
`review.json` (`ReviewDoc`, plan stage): items `{id, prio P0-P3, kind, obj?, n0, n1, box?, note}`; kinds
`track_lost | long_gap | edge | low_score | candidate | no_face_head | audio`. Verify residuals would become P0 items
`residual` (server merges `verify/report.json` residuals), but verify currently leaves `residuals` empty: re-detected
faces are informational (`validator.informational`), since the operator decides which faces to redact. Visit/resolution state: `review_state.json` (server).

### 5.8 Render / verify / export documents
`render/meta.json` (`RenderMeta`): `{sha256, plan_rev, plan_sha256, codec, frames, elapsed_s}` — `plan_sha256 =
common.jsonio.sha256_json(plan)`. `verify/report.json` (`VerifyReport`): `{status pass|warn|fail, render_sha256,
plan_rev, plan_sha256, checks:[{id, status, detail, frames}], residuals:[{n, box, score, covered}], validator:{model,
threshold, independent, backend ("CoreML" | "CPU (cv2)"), ...}, incremental}`; check ids `frames pts coverage pixelate fidelity container metadata bytescan
audio redetect`. `fidelity` and `redetect` are advisory (always `pass`, findings in `detail` /
`validator.informational`), as are source-string hits in `bytescan`; the other checks gate. A report is **current** iff its `render_sha256` and `plan_sha256` match `render/meta.json` and the
current plan. `export/manifest.json` (`ExportManifest`).

### 5.9 Settings, presets, ETA
`Settings` (operator choices, stored in job.json/batch): `detect {enabled}`, `motion {enabled}` (both default
true; decision 11), `preset fast|balanced|thorough` (default balanced),
`classes {face:{enabled, head_fallback?}, plate:{enabled}, text:{enabled}}` (defaults: face on, plate/text off),
`threshold` 0.5, `style pixelate|solid` (pixelate), `block_pct` 3.0 (pixelation cell, % of the frame's shorter side;
the plan stores it resolved per video as `render.block_px` = `presets.block_px_for`, e.g. 32 at 1080p, 65 at 4K; a
legacy `block_px` setting is read as px at 1080p), `margin_scale` 1.0, `merge_overlap` 0.6 (0 = off;
track merges a face/head object into a more reliable one it overlaps on >= this share of its frames), `audio keep|drop` (keep),
`quality standard|archival`. Concrete preset passes: `common.presets.PRESETS`; class catalogue (experimental /
manual-only flags) `CLASS_CATALOG`; head fallback off by default in every preset; the user can turn it on (`presets.head_fallback`).
ETA: `common.eta.estimate_cost(probes, settings, stages, start_at, calibration, factors) → Estimate`;
`Calibration` = seconds per display-Mpx-frame per preset and stage + extras (`head_<preset>`, `plate_<preset>`,
`text`) + per-file overhead + copy bytes/s; written by `bench.calibrate`; history (`record_history`,
`history_factors`) scales estimates by the median actual/estimate ratio of the last 20 runs per (stage, preset).

### 5.10 Progress, audit, licences
`progress.json` / SSE `progress` (`ProgressDoc`): `{job_id, stage, state, done, total, fraction, msg, rate, eta_s,
job_eta_s, updated}`. `audit.jsonl`: `{seq, t, actor cli|ui|worker, event, args, prev, h}`, `h = sha256(prev +
canonical JSON of the other fields)`; `common.log.audit_check`. Events: `<stage>.done|failed`, `plan.ops`,
`plan.undo`, `review.visit`, `export`. Logs/audit never contain pixels or source tag values.
`licenses.json` (repo root) is the single licence source: `common.licenses.load()` / `to_markdown()`.

## 6. Errors and exit codes
`common.progress`: `StageError(msg, code)` (expected failure; 2 usage/dependency, 3 blocking findings),
`UnsupportedInput` (4), `IntegrityError` (5), `Cancelled` (130 in the CLI). Anything else = bug (exit 1). The
pipeline records the exception text in `StageState.error` and the traceback in `logs/<stage>.log`.

## 7. Stage functions and progress/cancel conventions
Every stage (`common.jobs.STAGE_FUNCS`):
```python
fn(job: JobPaths, settings: Settings, progress: ProgressFn, cancel: CancelToken, **args) -> StageResult
```
- `progress(done, total, msg="")` at least every second of work (frames for decode-bound stages); cheap to call.
- `cancel.is_set()` polled at least every second; on True raise `Cancelled` (leave no partial files under final names).
- Return `StageResult(outputs=[job-relative paths written], stats={...})`; pipeline fingerprints outputs, writes
  job.json, history and audit. Stages do **not** write job.json. Use `common.log.stage_logger(job, stage)` for logs,
  `job.tmp` for scratch. Read settings from the argument, never from job.json.
- Settings-driven skips are decided at job creation, not inside stage functions. Stage args: `plan(force=False)`, `render(force=False)`, `verify(incremental=None)`, `export(dest_dir, name="",
  include_report=False)`.

## 8. Python API per stream (signatures in the stub modules; docstrings are part of the contract)
| Function | Owner | Called by |
|---|---|---|
| `ingest.ingest(job, settings, progress, cancel)` | RENDER | pipeline |
| `motion.compute_motion(job, settings, progress, cancel)` | DETECT | pipeline |
| `detect.detect(job, settings, progress, cancel)` | DETECT | pipeline |
| `track.track(...)`, `track.draft_plan(..., force=False)` | DETECT | pipeline (`pipeline.stages.plan` = `draft_plan` + `render.write_default_thumbs`) |
| `track.follow_object(job, n, box, direction, max_s, progress, cancel) → (keys, lost, stopped)` | DETECT | server |
| `bench.calibrate(work, sample=None, progress, cancel) → Calibration` | DETECT | server, CLI `bench` |
| `render.render(..., force=False)`, `render.preview_frame(job, n, mode) → RGB ndarray` | RENDER | pipeline / server |
| `render.write_default_thumbs(job, objects, progress, cancel) → int`, `render.thumb_frame(job, n)` | RENDER | pipeline (plan stage) / server |
| `verify.verify(..., incremental=None)` | RENDER | pipeline |
| `export.export(..., dest_dir, name, include_report)`, `export.hygiene_audit(work) → dict` | RENDER | pipeline / server |
| `pipeline.run_stage`, `create_batch`, `enqueue`, `cancel_job`, `retry`, `recover`, `run_worker` | SERVER | CLI, server |
| `server.create_app(work, token, dev)`, `server.serve(port, open_browser, dev, work, start_worker)` | SERVER | CLI |
| `common.plan.motion_context`, `shot_bounds(n, n_frames, cuts)`, `materialise*`, `apply_ops`, `empty_plan` | M0 (frozen) | render, verify, server, track |
| `common.*` (`plan`, `paint`, `video`, `eta`, `jobs`, `presets`, `log`, `licenses`) | M0 (frozen) | all |

## 9. REST API (WS-SERVER implements, WS-WEB consumes)
Base `http://127.0.0.1:<port>`. JSON bodies are the models named (in `contracts.models` / `contracts.api`), keys as
on disk. **Security**: `serve` prints `/?t=<token>`; that request sets cookie `vr=<token>` (HttpOnly,
SameSite=Strict) and redirects to `/`; every other request needs the cookie (or header `X-VR-Token`); `Host` must be
`127.0.0.1:<port>` or `localhost:<port>`; non-GET with an `Origin` must match it; else 403. `--dev` skips the
token only. All responses: `Cache-Control: no-store`; HTML: `Content-Security-Policy: default-src 'self'; img-src
'self' blob: data:; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'`. Errors: `{"error": code,
"detail": text}` with 400/403/404/409 (stale rev, deps not done, job busy)/422 (validation)/500.

| Method + path | Request | Response |
|---|---|---|
| `GET /` , `GET /static/*` | | web app (`web/static/index.html`, hash routes `#/setup`, `#/queue`, `#/job/<jid>`, `#/licenses`) |
| `GET /api/health` | | `{ok, version, noncommercial: true, worker: {alive, pid, heartbeat, current}}` |
| `GET /api/licenses` | | `licenses.json` |
| `GET /api/presets` | | `presets.presets_public()`: `{presets: {id: {label, description, head_fallback_default}}, classes: CLASS_CATALOG, defaults: Settings}` |
| `GET /api/hygiene` | | `export.hygiene_audit(W)` = `{"checks": [{id, status: pass/warn/fail, detail}]}` (integration) |
| `GET /api/volumes` | | `[Volume]` mounted under `/Volumes` (+ free space of W as `{path: W}` entry last) |
| `GET /api/files?root=<abs>&depth=3` | | `[FileEntry]` (root must be under `/Volumes` or `$HOME`; skips hidden and `._*`) |
| `GET /api/source?path=<abs>` | | the source video bytes (Range-capable), for the setup-screen preview; video extensions under the allowed roots only |
| `POST /api/probe` | `ProbeRequest` | `[FileProbe]` |
| `POST /api/estimate` | `EstimateRequest` | `Estimate` (default `start_at` = now + remaining queue ETA) |
| `GET /api/calibration` · `POST /api/calibration/run` | | `Calibration` · 202 `{started: true}` (409 if the worker is busy; progress via SSE `bench`) |
| `POST /api/batches` | `CreateBatchRequest` | 201 `BatchSummary` |
| `GET /api/batches` · `GET /api/batches/{bid}` | | `[BatchSummary]` newest first · `BatchSummary` |
| `POST /api/batches/{bid}/cancel` | | `BatchSummary` |
| `DELETE /api/batches/{bid}?confirm=<bid>` | | 204; deletes `batches/<bid>.json` and every job directory of the batch (all working files; sources on the stick and exports untouched); 409 `batch_busy` while any job has a queued/running stage (nothing deleted) |
| `GET /api/jobs?batch=&status=` | | `[JobSummary]` |
| `GET /api/jobs/{jid}` | | `{job: JobDoc, summary: JobSummary, index: IndexDoc|null, progress: ProgressDoc|null}` |
| `POST /api/jobs/{jid}/run` | `RunStagesRequest` | `JobSummary` (queued, priority 10) |
| `POST /api/jobs/{jid}/cancel` · `POST /api/jobs/{jid}/retry` | · `RetryRequest` | `JobSummary` |
| `DELETE /api/jobs/{jid}?confirm=<jid>` | | 204 (purge; 409 while running) |
| `GET /api/jobs/{jid}/log/{stage}?tail=200` | | `text/plain` |
| `GET /api/jobs/{jid}/audit` | | `{ok, bad_seq, entries: [AuditEntry]}` |
| `GET /api/events` | | SSE: `progress` ProgressDoc (≤ 1/s/job), `job` JobSummary, `batch` BatchSummary, `batch_deleted` `{id}`, `worker` `{alive, pid, heartbeat, current}`, `bench` `{fraction, msg, done}`; `: ping` every 15 s. `?for=<s>` ends the stream after that long (`for=0`: initial snapshot only) |
| `GET /api/progress` | | polling fallback `{jobs: [JobSummary], progress: [ProgressDoc], worker}` |
| `GET /api/jobs/{jid}/proxy.mp4` · `/render.mp4` | | `video/mp4`, HTTP Range (206) |
| `GET /api/jobs/{jid}/index` | | `IndexDoc` |
| `GET /api/jobs/{jid}/motion` | | `MotionDoc` incl. `T` (the JS mirror needs it); 404 when motion was skipped |
| `GET /api/jobs/{jid}/plan` | | `PlanDoc`, header `ETag: "rev-<n>"` |
| `POST /api/jobs/{jid}/plan/ops` | `OpsRequest` | `OpsResponse`; 409 `{"error":"stale_rev","detail":"<current rev>"}` |
| `POST /api/jobs/{jid}/plan/undo` · `/plan/redo` | `{base_rev}` | `OpsResponse` |
| `GET /api/jobs/{jid}/detections?from=&to=&min=0.1&max=1` | | `{frames: {"<n>": [[x0,y0,x1,y1,score,cls], ...]}}` (all detectors; `max=0.3` = "possible face" layer) |
| `GET /api/jobs/{jid}/frame/{n}.png?mode=final|source&crop=x0,y0,x1,y1&w=` | | PNG from `render.preview_frame` (exact render pixels for `final`) |
| `GET /api/jobs/{jid}/thumb/{oid}.jpg?n=` | | ≤ 128 px source crop (object middle key, or n) for sheets. Default thumbnails are written by the plan stage; others are made by a per-job sweep that decodes the queued frames in increasing order (server/thumbs.py), cached in memory and `<job>/thumbs/`; ETag = (object, frame, box). Extra query params (the UI's `b=` box) are cache keys only |
| `POST /api/jobs/{jid}/thumbs` | | 204; queue every object's default thumbnail now (the review screen calls it on open) |
| `POST /api/jobs/{jid}/follow-scene` | `FollowSceneRequest` | `FollowResponse`: object `{id: m<k>, origin: manual, follow: scene, keys: [[n, box, manual, 0]], span: [n0, n1] or shot_bounds}` (not yet in the plan; client sends an `OpPut`); 409 without motion.json |
| `POST /api/jobs/{jid}/follow-object` | `FollowObjectRequest` | `FollowResponse` (synchronous, ≤ ~10 s) |
| `GET /api/jobs/{jid}/review` | | `{items: [ReviewItem + {visited, resolution}]}` sorted P0..P3, then n0 (incl. verify residuals as P0) |
| `POST /api/jobs/{jid}/review/visit` | `VisitRequest` | `{ok: true}` |
| `GET /api/jobs/{jid}/verify` | | `VerifyReport` (404 if none); header `X-Verify-Current: 1|0` (§5.8) |
| `POST /api/jobs/{jid}/export` | `ExportRequest` | `JobSummary` (export queued); 409 `export_gate` with the reasons of `export.check_gate` (the ONE gate: verify not `fail`, render+plan sha current, every residual cluster (`verify.residual_clusters`, ids `verify.residual_item_id`) and P0 item resolved, every P1 visited, source hash) when a current verify report exists; `dest_dir` must exist (integration) |
`JobSummary.eta_s` / `finish_at` and `BatchSummary.eta_s`: server ETA service = remaining queued stages' estimates
(calibration × history factor) + running stage `(total − done) / rate` from progress.json.

## 10. Web app contract (WS-WEB)
Screens: **setup** (pick volume → files with probe info → settings: preset, threshold, classes with
"experimental"/"manual region only" badges, style, audio → live `POST /api/estimate` showing per-file and total time
and the expected finish clock time; "Licences" link; hygiene warnings; Start batch), **queue** (batches/jobs, stage
bars from SSE, ETA + finish time, cancel/retry, per-stage log viewer), **review** (ported from
`prototypes/review_ui`: proxy player with frame-accurate overlay, timeline, object list, risk-ranked review list,
drag/resize = `key` op, span trim, enable toggles, undo/redo, region brush `B` (draw a box → new region with
start/end frame; boxes on further frames = keyframes of its motion path; follow selector none / scene (hidden
without motion data) / object (runs `follow-object`, result stays editable)), follow-object `T`, exact preview PNG, audio keep/drop/mute ranges, render/verify/export controls with the verify
report), **licences** (from `/api/licenses`). Required modules: `materialize.js` (line-by-line mirror of §5.2;
must reproduce `tests/golden/materialize_vectors.json`, exercised by `static/selftest.html?golden=1`) and the
frame mapping of §4. No external assets, no inline scripts (CSP), keyboard flow per ARCHITECTURE §10.

## 11. Fixture job
`tests/fixtures/make_fixture_job.py WORK [--render]` (or pytest fixture `fixture_job`): 640×360, 30 fps, 90 frames,
B-frames, AAC; camera pan +2 px/frame then a shot cut at 60; faces A/B/C (B split across the cut into t2/t3, with
a detection gap 30-35); frame number stamped as a 12-bit barcode bottom-left. Writes a complete job `j_fixture0001`
(all overnight stages done, schema-valid detect/tracks/motion/plan/review, a follow="scene" region `m1` with one
keyframe, a disabled solid region `m2`, a follow="object" face `m3`) and batch `b_fixture`; `--render` adds `render/out.mp4` painted with `common.paint` and a
sample (unchecked) pass `verify/report.json`. `--manual` builds the manual-only job `j_manual0001` / batch `b_manual`
(detect + motion disabled → `skipped`; no `detect/`, `motion.json`, `tracks.json`; plan = a 3-keyframe motion-path
region `m1` with span 10-80 plus a static solid OSD region `m2`); pytest fixture `manual_job`. Serve it with `VIDEOREDACT_WORK=WORK python -m videoredact serve --dev`.

## 12. Change control
Contract changes (models, signatures, API rows, materialise/paint rules) go through the integration stream: bump the
schema major when incompatible, regenerate `tests/golden/materialize_vectors.json` (`tests/golden/make_vectors.py`),
update this file. Additive optional fields are compatible.
