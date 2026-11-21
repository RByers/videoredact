# Architecture: offline video redaction tool (v1)

Status: draft, 2026-11-21. Requirements: `REQUIREMENTS.md` (R-xx, T-xx). Validation: `VALIDATION_PLAN.md` (V-x).
Evidence keys as in REQUIREMENTS.md (MF, TO, SV, ML, PDT, PRV, PUI, PRC). **[M]** measured, **[A]** assumed.

## 1. Principles
1. **Fail closed.** Leaks are failures; over-redaction is a cost (TO preamble). Every uncertain case is redacted *and* queued.
2. **Frame index is the identity.** Everything is keyed by decoded-frame index `n` + display-space source pixels (PRV §9.6, PUI).
3. **Immutable machine output + operator layer.** Tracks are never edited in place; edits are a replayable layer (PUI).
4. **One renderer path** for preview, draft, final (R-11); **verify shares no code with render** (PRV §6). 5. **Stages are files**: idempotent, resumable.

## 2. CLI (single entry point `bin/redact`, Python package `redact/`)
| Command | Reads | Writes (job dir) | Notes |
|---|---|---|---|
| `redact ingest SRC... [--job-root DIR]` | source (read-only) | `source/`, `probe.json`, `index/frames.json`, `proxy/` | Hash, copy, probe, refuse unsupported (R-19), build proxy |
| `redact detect JOB [--thorough]` | source, index | `detect/<model>.jsonl.gz` | All detectors, incl. sub-threshold candidates ≥0.1 (§6) |
| `redact track JOB` | detect/* | `tracks.json`, `groups.json` | Leak-prevention chain (§7); refuses to replace tracks that have edits unless `--force` (archives edits) |
| `redact review JOB... [--port 0]` | all | `edits.json`, `audit.jsonl` | Web app on 127.0.0.1 (§16); prints tokenised URL |
| `redact render JOB [--draft]` | source, tracks, edits, settings | `render/out.mp4`, `render/plan.materialized.json.gz` | §14; `--draft` = fast VT encode for verify/scan |
| `redact verify JOB` | source, plan, render | `verify/report.json` | §15; exit 0 = PASS, 3 = blocking findings |
| `redact export JOB DEST` | render, verify, edits | `DEST/<name>.mp4` [+ report, D11] | Gate (§15); re-hashes source; writes manifest |
| `redact auto SRC... ` | | all of the above up to draft verify | Unattended; audio per policy default (D6); never exports |
| `redact status/log/purge JOB`, `redact selftest [--full]` | | | `log --check` verifies hash chain (R-16); purge deletes job dir; selftest = imports, hashes, encoders, offline render+verify of a bundled clip, network-deny check |
| `redact deploy DEST` (dev Mac only) | repo + vendor + models | bundle on stick | §18 |
Exit codes: 0 ok, 2 usage, 3 blocking findings, 4 unsupported input, 5 integrity failure (hash/schema/frame count).

## 3. On-disk layout
Job root `~/RedactWork/` (internal disk, never the stick; R-03). Job id = `j_` + 10 hex of source SHA-256 (no source name in paths).
```
~/RedactWork/j_3f9a0c12de/
  job.json            source path+name, sha256, size, ingest time, tool version, stage states + input hashes
  source/src.<ext>    read-only working copy (chmod 0444) [or reference, D12]
  probe.json          ffprobe JSON (all streams, side data, tags) - never leaves the job dir
  index/frames.json   {"n":N,"time_base":"1/15360","pts":[...],"key":[...],"rotation":90,"sar":"1/1","w":..,"h":..,"pix_fmt":..}
  proxy/proxy.mp4     CFR, 1 proxy frame per source frame, <=1080p, H.264 8-bit, -bf 0 -g 12, rotation baked (PUI)
  detect/*.jsonl.gz   per frame: [n, [[x0,y0,x1,y1,score,cls], ...]] per model, display-space source px
  tracks.json         machine objects (schema §5.1)          groups.json   person-group suggestions (§10)
  edits.json          operator layer (§5.2)                  settings.json resolved policy profile (§5.3)
  render/             out.mp4, plan.materialized.json.gz       verify/report.json  checks + re-detection residuals
  audit.jsonl         hash-chained log (§5.4)                  manifest.json       written at export
```
`export` writes only `<DEST>/<name>.mp4` (operator-chosen or `redacted_<jobid>`) [+ sanitised `<name>.report.json` if D11; no source name/tags].

## 4. Frame identity (index ↔ pts)
- `n` = 0-based count of frames emitted by PyAV's decoder for video stream 0 in presentation order with default edit-list
  handling and no frame dropping. `index/frames.json` stores pts[n] in the stream time base. **[M]** equals ffmpeg CLI
  passthrough on all 6 PRV inputs incl. VFR, B-frames, 2.5 s start offset (PRV §1, §9.6).
- Every stage that decodes asserts `count == index.n` and (for render/verify) pts equality; mismatch = exit 5 (PUI risk 4).
- Proxy frame `n` is presented at `n/F` (F = exact rational average rate); UI seeks to `(n+0.5)/F` and reads
  `n = round(mediaTime·F)` from rVFC (**[M]** 0 mismatches; seeking to `n/F` lands on n-1 in 32-68%, PUI).
- Coordinates: display space (rotation applied, SAR-corrected to square pixels), float source px, x1/y1 exclusive.
  Non-square SAR: detection on the rescaled frame (PDT Q1 [M]); renderer maps boxes to coded pixels, rounding outward [A].

## 5. Data formats
### 5.1 `tracks.json` (machine, immutable per run)
```json
{"schema":"redact.tracks/1","video":{"sha256":"…","n_frames":428,"fps":"30/1","w":1080,"h":1920},
 "params":{"profile":"P","models":{"yunet-2023mar":"sha…","rtmo-m":"sha…"},"max_gap":45,"pad":[15,15],"hash":"…"},
 "objects":[{"id":"o17","class":"face","origin":"detector","span":[12,111],"max_score":0.91,"n_det":61,
   "keys":[[12,634.8,1280.6,723.1,1388.8,"pad",0],[27,640.1,1279.0,728.4,1386.2,"det",0.61],[96,…,"det",0.90],[111,…,"pad",0]],
   "flags":["long_gap:40-88"],"risk":0.42,"group":"p3","merged_from":["t17","t88"]}]}
```
`class` ∈ face|plate|head|person_fallback|text|region|manual; `origin` ∈ detector|fallback|manual|brush. Key = `[n,x0,y0,x1,y1,kind,score]`, `kind` ∈ det|pad|manual|prop|static.
**Interpolation rule (normative, Python + JS, golden-tested):** for `n` in `span`: the key at n if present, else linear interpolation
of the 4 coordinates between nearest keys a < n < b; hold before the first / after the last key; no box outside `span`. Non-key boxes
have kind `interp`. `track` writes pad keys explicitly (constant-velocity, clipped), so no motion model is needed. Geometry is stored
undilated; margins come from settings at materialisation (the "buffer size" slider is global and retroactive).

### 5.2 `edits.json` (operator layer, append-only op list + compacted state)
Ops: `set_redact(obj, bool)`, `set_review(obj, accepted|off)`, `corr_key(obj, n, dx0,dy0,dx1,dy1)` (PUI semantics:
effective = base + corr, corr linear between corr keys, held outside), `pin(obj,n)` (Shift-drag single-frame fix),
`set_span(obj,a,b)` (extend holds nearest box), `add_manual(obj, keys)`, `merge(a,b)`, `split(obj,n)`, `set_style(obj|class)`,
`audio(decision, ranges)`, `group_off(group, confirmed_objs)`, `reason(obj, text)`. Each op has `seq`, `t`, `inverse` → undo/redo.

### 5.3 `settings.json` (policy profile, versioned and hashed; per class)
`{"profile":"default/1","classes":{"face":{"enabled":true,"style":"solid","color":[16,128,128],"margin_pct":25,"margin_up_pct":15,
"min_margin_px":8,"pad_s":0.5},"plate":{…},"person_fallback":{"region":"upper_30pct"}},"audio":{"auto_default":"drop"},
"encode":{"sdr":"h264_videotoolbox","hdr":"hevc_videotoolbox_main10","bitrate_ladder":{…}},"thresholds":{…}}`.
Materialised box = clip(even_round_outward(dilate(base+corr, margins)), frame); min margin ≥ 8 px for codec bleed (PRV §6 [M]).

### 5.4 `audit.jsonl` — `{"seq":41,"t":"…","actor":"cli|ui","event":"render","args":{…},"in":{…sha},"out":{…sha},"prev":"<h40>","h":"sha256(prev||json)"}`; no pixels or source tags (T-10).

## 6. Detection profiles (PRC [M]: WIDER FACE val, 500 images, 4,617 faces; covered = centre + ≥70% area inside 25%-dilated boxes)
| | **P: permissive (default)** | **N: non-commercial (needs D1)** |
|---|---|---|
| Faces | YuNet 2023mar multi-scale (full + 640 tiles + 2x 320 tiles) + long-side-640 pass, score ≥ 0.3 | SCRFD-10G multi-scale, score ≥ 0.2, CoreML EP |
| Heads | RTMO-m (Apache-2.0) on 640 tiles → keypoint head box (square, max(1.3×nose/eye/ear span, 0.6×shoulder width)), person ≥ 0.3 | same |
| Recall <10 / 10-16 / 16-32 / ≥64 px; all ≥10 px | 78 / 86 / 95 / 99.9%; **94.6%** | – / 87 / 96 / 99.8%; **95.6%** (faces only: 95.0%) |
| Non-face area blacked out (upper bound) | **16%** | **7.3%** (faces only: 3.3%) |
| ms/frame 1080p, every frame | ~1,560 (YuNet multi 376 CPU + RTMO tiles 1,170 CoreML) | ~1,670 (SCRFD tiles 497 + RTMO tiles 1,170); SCRFD full alone 56 |
Both profiles: plates = yolo-v9-t-640 on 640 tiles, CoreML EP, model re-exported **without built-in NMS** (CoreML EP fails on
built-in NMS, PDT Q2/PRC [M]); plate recall **not measured**. Candidates: face scores 0.1-0.3 stored, shown, not applied (§11).
Presets: `sensitive` = YuNet 0.25 (95.5%, 20.6% area) or dilation 50% (96.0%, 22%) (PRC [M]). Dropped: Apple Vision faces
(27% ≥10 px, +0.0 pts in the union), Vision humans/pose, YOLOX+RTMPose (slower, CoreML fails), rtmlib (needs `opencv-python`,
conflicts with `opencv-contrib-python-headless`; RTMO pre/post re-implemented on ORT, ~80 lines) (PRC [M]).
**Validator** (verify only, §15): the other profile's face detector at score 0.2, full every frame + tiles every 2nd frame
(N for P plans if D1 allows internal QA use, else YuNet multi at 0.2 + 50% dilation check).
**Cadence** (default; `--thorough` = everything every frame): YuNet full + long-side-640 every frame, tiles + 2x tiles every 3rd,
RTMO tiles every 6th, plate tiles every 3rd, tracker bridges (≈380 ms/frame P, ≈450 ms N). **[A]** untested: PRC argues video
recall should exceed static recall (faces move < 2 px/frame), but it becomes default only if V-A shows no loss vs `--thorough`.
Registry: each model = id, SHA-256 (checked at load), licence tag, adapter; profile = list of (model, scales, threshold, cadence).

## 7. Tracking and the leak-prevention chain
Tracker = PDT Q3 ByteTrack-style port [M]: split 0.6/0.3, Hungarian IoU on 1.6x CV predictions, low-score 2nd association, **no
confirmation**, max age 1 s, duplicate merge, fragment link + gap fill ≤1.5 s (longer: bridged, flagged `long_gap`), pad 0.5 s, dilate 25% (+15% up).
| Link | Mechanism | Evidence |
|---|---|---|
| L1 | Multi-scale + low thresholds (0.3; `sensitive` 0.25); candidates ≥0.1 kept for review | PRC [M]: each −0.1 threshold ≈ +3-4 pts on 10-32 px |
| L2 | Every detection ≥ 0.3 belongs to a redacted object (no confirmation) | PDT Q3 [M]: 0 uncovered frames by construction |
| L3 | Gap fill + fragment link + pad + dilation | PDT Q3 [M]: removes 82-95% of flicker events; 8/8 residuals inspected were metric artefacts [by eye] |
| L4 | RTMO head boxes (incl. backs of heads, profiles, looking down); person-level head toggle (§11) | PRC [M]: ≥64 px 97.6→99.9%; no help < 16 px |
| L5 | Min margin 8 px, even-rounded boxes (chroma), fill before encode | PRV §6 [M] (bleed ≤ ~7 px) |
| L6 | Operator review queue + miss-hunting (§11) | [A], V-H |
| L7 | Verify coverage/frames/pts on every render; re-detection on output (§15) | PRV §7 [M] (all 8 faults caught) |
| L8 | Export gate: no unresolved residual hit, no unvisited P0/P1 item | R-15 |

## 8. Default-on redaction (R-07, D3)
Every detected, head, manual and brushed object starts `redact=true`. Why: (a) the audit penalises leaks, not over-redaction (brief);
(b) at 76-700 tracks per crowd clip (PDT Q3 [M]) opt-in turns every missed click into a leak, default-on only into over-redaction;
(c) operator time goes to misses, not confirming true positives (MF toil 2). Cost: FP area (16% for P, 7% for N, PRC [M]) unless bulk-switched off (§11).

## 9. Manual "redact this object" (R-08)
1. Operator presses `R` and clicks a face (snaps to any candidate/detection box under the cursor in this frame) or drags a box.
2. Server `POST /api/propagate {n, box}`: (a) **detection-assisted**: link existing detector tracks/candidates that overlap the
   box (IoU ≥ 0.3) and continue through them; (b) between/after detections run OpenCV CSRT (Apple `VNTrackObjectRequest` if
   P11 shows it better) **forward and backward** on source frames until confidence drops, the box jumps > 50% of its size,
   or 10 s; (c) stop points become `track_lost` queue items with a marker on the timeline.
3. Result = normal object (`origin:manual`, `prop` keys compacted at 1 px error, padded); at a lost marker: drag, `T` continues.
   Propagation quality (P11) is **not measured** [A]; part of M1-W3 and V-A.

## 10. Person grouping (R-21) — suggestion only
SFace + average-linkage (cos ≥ 0.363) + cannot-link for co-occurring tracks (PDT Q3 [M]: ~2x fewer units, but ≥6/17 groups mixed
people on small faces). "Off" on a group opens its tracks' thumbnails; only checked tracks turn off. "On" applies directly (safe).

## 11. Risk-ranked review and miss-hunting (R-10)
Operator time goes to the things that can leak. Queue order (each item auto-seeks and loops its frames):
| Prio | Items | Action |
|---|---|---|
| P0 blocking | verify failures; validator residual hits on the draft output (unredacted detection < 90% inside a fill) | add/extend object or mark "not sensitive" with reason |
| P1 must-visit | person tracks with no face/head box; head boxes with no face track; `track_lost`; `long_gap` bridges; objects touching frame edge at span ends; manual objects | accept / fix / `T` continue |
| P2 miss-hunt | "possible face" layer (score 0.1-0.3) not covered; frames where track coverage drops; scan view | `R` to redact, `Enter` dismiss |
| P3 optional FP cleanup | short low-score tracks (≤2 dets, max < 0.6: ~45% of tracks, PDT Q3 [M]), OSD/text-like plates | bulk off |
Keys: `J/K` next/prev item, `Enter` accept+advance, `D` toggle redact, `R` redact-this, `T` continue tracking, `[ ]` trim span,
`, .` prev/next key, `Space` play, `Alt` 0.25x, `←/→` (±1, Shift ±10), `S` scan view, `G` group sheet, `Z`/`Shift+Z` undo/redo.
Bulk: by class, by filter (score/length/size/edge), by group sheet, "all P3". Residual-miss tools (PRC: R misses blur ~25%,
dark ~15%, partial coverage ~20%, occlusion ~15%, posters/screens ~10%; 22% of < 10 px faces): **person-level head toggle**
(per person or global: redact the RTMO head box, else top 30% of person box, on every frame of that person); **region brush**
(`B`: paint a static or keyframed region for crowds of tiny faces, posters, screens); **crowd tile review** (zoomed tile-by-tile).
**Scan view:** grid of draft-redacted frames every 0.5 s with candidate outlines; click a face → manual object + propagation.
Tiles are marked visited; export needs the scan completed (or waived with a logged reason). Fast scan = 2-4x draft playback.

## 12. Redaction styles (R-11, D4)
`solid` default (constant YUV colour, black). `pixelate` = ≤4×4 cells/box, 3-bit, noise, over solid (PRV §9.3), with UI warning
"cosmetic: reveals coarse colour/shape, weaker than solid". Gaussian blur **not offered** (reversible, multi-frame super-resolution,
TO §2.5). Shape: box default; ellipse COULD (R-32). Preview: CSS overlay live + exact server PNG.

## 13. Audio policy (R-12, D6)
Per video in `edits.json`: `drop` | `keep` (AAC re-encode, same layout) | `mute` ranges (zeroed, ±150 ms pad, optional tone). Never
packet copy (PRV §4). Render exits 3 if undecided; `auto` applies the policy default (drop) + a P1 "audio decision" item. **[M]** muted
RMS = 0, level kept; **[A]** A/V sync (~21 ms AAC priming shift, PRV §4). Proxy audio is time-stretched for VFR (preview only).

## 14. Renderer (R-13, R-14) — PyAV, from PRV renderer A
Decode stream 0 (sw; VT decode optional) → frame `n` → reformat to 4:2:0 (8-bit `yuv420p`, 10-bit `p010le`/`yuv420p10le`)
→ rotate planes 0/90/180/270 (np.rot90; flips/other matrices = exit 4) → fill materialised boxes in YUV → encode with
`frame.pts` and source time base (exact VFR, start offset kept [M]). Interlaced: deinterlace `bwdif` send_frame (frame count
kept) [A]. Encoders: SDR `h264_videotoolbox`, HDR `hevc_videotoolbox` Main10 `hvc1`, bitrate ladder (start: 15 Mb/s 1080p,
45 Mb/s 4K; quality sweep pending, PRV §9.4); `--archival` = libx264 crf 18 / libx265 (D5). VT ≈154 fps 1080p, 46-49 fps 4K60 [M].
Hygiene: new MP4, streams added before first mux, `+bitexact`, `+faststart`, no metadata/chapters, colour tags copied, SEI filter.
**Open (PRV §9.1):** stripping all SEI drops HDR10 mastering/CLL; selective strip or re-inject; until then HDR10 outputs WARN.

## 15. Verify and export gate (R-15)
`redact/verify/` must not import `redact.render` (enforced by an import test). Source frames via ffmpeg CLI, output via PyAV (PRV §6).
Checks: (i) frame count + per-frame pts (0.5 ms) + ordering; (ii) coverage per materialised box (interior flatness, 4 px ring);
(iii) outside-box luma PSNR ≥ 28 dB; (iv) container whitelist, exiftool forbidden keys, zero dates, raw byte scan for source tag
values, filename, GPS, encoder strings; (v) **re-detection** on the output with the validator set (§6) at higher cost (lower threshold,
2x tiles, every frame): any hit < 90% inside a fill → P0 item; (vi) optional second decoder (R-27).
Export gate: verify PASS on the **final** render (not draft) whose input hashes match current tracks/edits/settings; no open P0;
all P1 visited; scan completed or waived; audio decided; source re-hash equals ingest hash. Export copies via a temp name then
renames, writes `manifest.json` to the job and appends to `audit.jsonl`.

## 16. Web app (R-09)
FastAPI + uvicorn on `127.0.0.1:<random>`; per-launch 128-bit token (cookie set from the printed URL); Host and Origin checks;
CSP `default-src 'self'`; no CORS; no external assets (T-08). Vanilla ES modules, no build: `player.js` (single rVFC loop,
`n = round(mediaTime·F)`), `overlay.js` (DOM boxes, canvas above 200), `timeline.js`, `queue.js`, `scan.js`, `keys.js`,
`materialize.js` (mirror of §5.1 rule, golden-tested). API: `GET /api/job`, `GET /api/objects?from&to` (materialised by server),
`POST /api/ops` (§5.2, returns new state hash), `POST /api/propagate`, `GET /api/frame/{n}.png?mode=final` (exact render via
renderer's fill function), `GET /api/queue`, `GET /api/scan`, `GET /proxy.mp4` (HTTP Range), `GET /thumb/{obj}.jpg`.
Edit semantics from PUI: drag on paused frame = corr keyframe; Shift+drag = single frame; span handles; autosave each op.
`?selftest=1` runs the barcode frame-accuracy test (proxy built with `--stamp`) and POSTs results to the job (V-F).

## 17. Performance budget (M1 16 GB, per minute of 30 fps video)
| Stage | 1080p | 4K | Basis |
|---|---|---|---|
| Ingest (copy, hash, probe) | < 0.2 min | < 0.5 min | [A] |
| Proxy encode | ~0.3 min | ~1 min | PUI [M] 4K ≈ 1x realtime |
| Detect P / N, `--thorough` (every frame, + plates) | ~50 / ~53 min | ~4x | PRC + PDT per-op [M]; 4K [A] |
| Detect P / N, staggered cadence (§6) | ~11 / ~13.5 min | ~40 / ~50 min | [A] from per-op [M] |
| Track, grouping | < 0.2 min | < 0.2 min | [A] |
| Render draft/final VT | 0.2 min | ~0.7 min | PRV §3 [M] |
| Verify (i-iv) | ~0.9 min | ~3 min | PRV §6 [M] 35 fps 1080p; 4K [A] |
| Re-detection (v), validator every frame + tiles every 2nd | ~6.5-9 min | ~25-35 min | [A] from per-op [M] |
Total ≈ 20-25 machine-min per min of 1080p30 [A]: one night (8 h) ≈ 20-25 min of 1080p or ~6 min of 4K. Detection dominates;
SCRFD-full-only (56 ms) or RTMO full-frame (132 ms) instead of tiles would cut detection several-fold but their video recall is unmeasured (D9).

## 18. Packaging and deployment (R-18)
Dev Mac (online): `scripts/install_deps.sh` (exists) fetches uv, python-build-standalone 3.12, wheels into `vendor/wheels`,
ffmpeg/ffprobe 9.1 (GPL, ML), models; all SHA-256 pinned in `scripts/deps.lock`. **Gaps:** exiftool currently comes from
another user's Homebrew; vendor Image-ExifTool (pure Perl; selftest checks `/usr/bin/perl`). Model deltas: add RTMO-m body7 640
ONNX (Apache-2.0, download.openmmlab.com) and plate ONNX re-exported without NMS; SCRFD-10G only in an N build (D1); no new Python
packages (no rtmlib). Install packages into the standalone interpreter (no venv) so the tree is relocatable [A; verify in P10].
`redact deploy DEST`: requires clean git tree; builds `dist/videoredact-<ver>-<sha>/` (git archive + vendor + models + `SHA256SUMS`
+ `install.sh` + `VERSION`), packs `videoredact-<ver>.tar.gz` (exFAT has no symlinks/permissions and creates `._*` files, TO §2.8;
zstd only if both ends' bsdtar support it, not assumed), and copies tarball + `install.sh` + `SHA256SUMS` to DEST.
`--folder` copies the tree directly for APFS/HFS+ sticks. Target: `bash /Volumes/X/install.sh [~/videoredact]` → verify sums
→ extract → `xattr -dr com.apple.quarantine` → `codesign -v` all Mach-O (ad-hoc re-sign if needed) → `redact selftest`. No root.
Runtime: `bin/redact` runs `vendor/python/bin/python3 -I -m redact` under `sandbox-exec` deny-network-except-loopback (T-01) [A].

## 19. Repo layout, testing, implementation plan
Repo: `bin/redact`, `redact/{cli.py,job,media,detect,track,plan,render,verify,review,deploy}/`, `ui/`, `scripts/` (+`sandbox.sb`),
`tests/{unit,golden,corpus,faults,e2e,ui}/`, `prototypes/` (frozen), `docs/`; gitignored: `vendor/ models/ samples/ work/ dist/`.
Testing: pytest per package; materialisation golden vectors in pytest **and** browser self-test; nasty corpus generated into `work/`;
PRV fault injection as regression; `@samples` e2e; pytest plugin failing on non-loopback sockets; import-boundary test (verify ↛ render).
| Milestone | Worktree (owned paths) | Depends | Done when |
|---|---|---|---|
| M0 Foundations (1 agent) | `bin/`, `redact/cli.py`, `redact/job/`, `redact/plan/`, `tests/golden/`, `ui/materialize.js` | — | Schemas §5 frozen, golden tests green, audit log + `log --check` |
| M1-W1 Media | `redact/media/`, `tests/corpus/` | M0 | ingest/probe/index/proxy pass V-E refusals + index equality |
| M1-W2 Detect | `redact/detect/` | M0 | registry, profiles P/N, RTMO heads, plate no-NMS export, candidate cache |
| M1-W3 Track | `redact/track/` | M0 | port tracker + chain, propagation API + P11 numbers, grouping |
| M1-W4 Render/verify | `redact/render/`, `redact/verify/`, `tests/faults/` | M0 | PRV results reproduced, selective SEI, audio modes, fault suite green |
| M1-W5 Review UI | `redact/review/`, `ui/` (except materialize.js) | M0 | prototype ported to §16 API on fixture job; undo; self-test |
| M1-W6 Packaging | `scripts/`, `redact/deploy/`, `install.sh` | M0 | deploy → install as other user offline → selftest PASS (P10) |
| M2 Integration (2 agents) | `redact/cli.py` auto/export; `redact/review/queue.py`, `ui/queue.js, scan.js` | M1 | auto end-to-end, queue + scan + export gate |
| M3 Validation (2-3 agents) | `tests/e2e/`, `docs/validation/` | M2 | VALIDATION_PLAN V-A..V-H executed and reported |
| M4 SHOULDs | per feature | M3 | static regions, text candidates, audio-range UI, worksheet |

## 20. Open decisions for the owner
| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Licence policy (now a precision trade-off, §6) | **P** permissive: 94.6% recall ≥10 px, 16% extra area blacked out. **N** SCRFD-10G (InsightFace weights non-commercial; commercial licence or retraining otherwise) + RTMO heads: 95.6%, 7.3% (3.3% faces only). Same recall; throughput similar when tiled (SCRFD's speed edge is full-frame only, 56 ms). Also: YuNet trained on WIDER (NC data), RTMO on Body7 (partly research-only); plate weights' data unstated (ML); GPL-3 ffmpeg | **Ship P as default** (no extra licence exposure, equal recall). If the owner confirms in writing that internal non-commercial use is acceptable, make **N the default** (≈2-5x less over-redaction, fewer FP objects) and use the other profile as validator. Get a legal view on NC-trained weights for both; GPL fine unless the bundle leaves the team |
| D2 | Redaction scope | faces only / whole heads incl. backs of heads / persons / plates / screens+documents+text / audio | Faces + RTMO head boxes incl. backs of heads (redacted by default) + plates; person-level head toggle on demand; region brush for crowds/posters/screens; text as review candidates; no whole-person by default |
| D3 | Default-on vs opt-in | default-on / opt-in / per-class | Default-on for all classes (§8) |
| D4 | Style default | solid black / solid other colour / pixelate | Solid; black unless the auditor prefers a distinctive colour (PRV §9.2) |
| D5 | Output format | MP4 H.264 SDR always (tone-map HDR) / HEVC Main10 preserve HDR / match source; keep VFR or force CFR; VT vs x264 | MP4; H.264 for SDR, HEVC Main10 for HDR; keep VFR + start offset; VT default, x264/x265 `--archival` |
| D6 | Audio default | drop / keep / decide per video | Required per-video decision; `auto` default drop |
| D7 | Burned-in timestamps/OSD/subtitles/IDs | keep / always redact / static region per job | Keep by default; one-click static region (R-22); ask what the auditor expects |
| D8 | Target machine(s) | same M1 / other Apple silicon, macOS versions / Intel | arm64, same or newer macOS major than build; Intel unsupported |
| D9 | Volume and throughput | hours/day, typical length, % 4K/HDR, turnaround | Supply numbers; we size cadence (hybrid vs thorough) and whether 4K runs overnight |
| D10 | Representative clips + audit details | owner supplies 5-10 clips (+ labels) and the auditor's checklist / tools | Yes; this is the single biggest de-risking input (VALIDATION_PLAN V-J) |
| D11 | What goes back on the stick | video only / + sanitised report / + SWGDE worksheet | Video + sanitised report only if the auditor uses it; never source names or tags |
| D12 | Working copy on a ~19 GB-free disk (TO §1) | copy source to internal disk / read source in place from stick / external SSD | Copy (stick can be removed, faster seeks); refuse when free space < 3x source; external SSD for 4K batches |
