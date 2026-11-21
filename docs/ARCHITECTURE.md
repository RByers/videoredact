# Architecture: offline video redaction tool (v1)

Status: draft, 2026-11-21. Requirements: `REQUIREMENTS.md` (R-xx, T-xx). Validation: `VALIDATION_PLAN.md` (V-x).
Evidence keys as in REQUIREMENTS.md (MF, TO, SV, ML, PDT, PRV, PUI, PRC). **[M]** measured, **[A]** assumed.
Sections marked **PENDING proto-recall** are placeholders for `research/proto-recall.md` (ensemble recall on WIDER FACE,
incl. head/person fallbacks) and are isolated so they can be replaced without touching the rest.

## 1. Principles
1. **Fail closed.** Leaks are failures; over-redaction is a cost (TO §0). Every uncertain case is redacted *and* queued.
2. **Frame index is the identity.** Everything is keyed by decoded-frame index `n` + display-space source pixels (PRV §9.6, PUI).
3. **Immutable machine output + operator layer.** Detections/tracks are never edited in place; operator edits are a separate,
   replayable layer (PUI §Recommended).
4. **One renderer code path** for preview frame, draft and final output (R-11). **Verify shares no code with render** (PRV §6).
5. **Stages are files.** Each CLI stage reads/writes files in the job dir, is idempotent (input hashes recorded) and resumable.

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
| `redact status/log/purge JOB` | | | progress; `log --check` verifies hash chain (R-16); purge deletes job dir |
| `redact selftest [--full]` | bundled synthetic clip | temp job | Imports, model + binary hashes, encoders, offline render+verify, network-deny check |
| `redact deploy DEST` (dev Mac only) | repo + vendor + models | bundle on stick | §18 |
Exit codes: 0 ok, 2 usage, 3 blocking findings, 4 unsupported input, 5 integrity failure (hash/schema/frame count).

## 3. On-disk layout
Job root default `~/RedactWork/` (internal disk, never the stick; R-03). Job id = `j_` + first 10 hex of source SHA-256
(no source filename anywhere in paths; the original name lives only in `job.json`).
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
  render/             out.mp4, plan.materialized.json.gz, preview cache
  verify/report.json  checks + re-detection residuals        audit.jsonl   hash-chained log (§5.4)
  manifest.json       written at export
```
Written back to the stick by `export` only: `<DEST>/<output-name>.mp4` (name operator-chosen or `redacted_<jobid>.mp4`)
and, if D11 allows, `<output-name>.report.json` (sanitised: hashes, versions, settings, object list, no source name/tags).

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
 "params":{"detectors":["yunet-2023mar@0.3:full+t640/3"],"max_gap":45,"pad":[15,15],"hash":"…"},
 "objects":[{"id":"o17","class":"face","origin":"detector","span":[12,111],"max_score":0.91,"n_det":61,
   "keys":[[12,634.8,1280.6,723.1,1388.8,"pad",0],[27,640.1,1279.0,728.4,1386.2,"det",0.61],[96,…,"det",0.90],[111,…,"pad",0]],
   "flags":["long_gap:40-88"],"risk":0.42,"group":"p3","merged_from":["t17","t88"]}]}
```
`class` ∈ face | plate | head | person_fallback | text | static | manual. `origin` ∈ detector | fallback | manual | static.
Key = `[n, x0, y0, x1, y1, kind, score]`, `kind` ∈ det | pad | manual | prop (tracker-propagated) | static.
**Interpolation rule (normative, shared by Python and JS, golden-tested):** for `n` in `span`, base(n) = key at n if present;
else linear interpolation of the 4 coordinates between the nearest keys a < n < b; before the first / after the last key:
hold. Outside `span`: no box. Materialised boxes carry kind `interp` when not on a key. Pad keys are written explicitly by
`track` (constant-velocity extrapolation clipped to frame), so materialisation needs no motion model. Undilated geometry is
stored; margins come from settings at materialisation (so the "buffer size" slider is global and retroactive).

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

### 5.4 `audit.jsonl`
`{"seq":41,"t":"…Z","actor":"cli|ui","event":"render","args":{…},"in":{"tracks":"sha…"},"out":{"out.mp4":"sha…"},
"prev":"<h40>","h":"sha256(prev||canonical_json(entry))"}`. Never contains pixels or source tag values (T-10).

## 6. Detection — **PENDING proto-recall** (replace this section's table when PRC lands)
| Role | Current choice | Evidence | Status |
|---|---|---|---|
| Face primary | YuNet 2023mar, full frame (long side 1280) every frame + native 640 px tiles (25% overlap), score ≥ 0.3 | PDT Q1 [M]: 82% recall/2.7 FP per frame (Yt, by-eye GT, ±15%); ≥0.5 drops to 55% | PENDING PRC (WIDER hard/medium/easy by size) |
| Face 2nd member | none yet. Apple Vision faces dropped (8% recall, 0 added faces) | PDT Q1 [M] | PENDING PRC: SCRFD (non-commercial, D1) / RetinaFace / 2x tiles |
| Head / person fallback | to be chosen; candidates RF-DETR-nano person (Apache-2.0) + "upper 30% of person box", head detector | PDT Q1 [M]: Vision humans found 0 persons in bodycam | PENDING PRC |
| Plates | yolo-v9-t-640 end2end ONNX, 640 tiles, CoreML EP; re-export without end2end NMS (numpy NMS) | PDT Q2 [M]: CoreML 1.5-9x faster; crashes on empty NMS | Recall **not measured** (no footage) |
| Candidates | every model's raw output down to score 0.1, stored, not redacted, shown in miss-hunting | §11 | [A] |
| Validator (verify only) | different family / higher cost than planning set | §15 | PENDING PRC |
Hybrid cadence (default; `--thorough` = tiles every frame): full-frame YuNet every frame, tiles + plate tiles every 3rd frame,
tracker bridges. **[A]** untested; V-A must show no recall loss vs every-frame tiles on video GT before it becomes default.
Detector registry: each model = id, file SHA-256 (checked at load), license tag, input/output adapter; adding one touches 1 file.

## 7. Tracking and the leak-prevention chain
Tracker = PDT ByteTrack-style port (PDT Q3 [M]): high/low split 0.6/0.3, Hungarian IoU on 1.6x-scaled constant-velocity
predictions, low-score second association, **no confirmation step**, max age 1 s, duplicate merge, fragment linking (≤1.5 s),
linear gap fill (≤1.5 s; longer gaps bridged too but flagged `long_gap`), pad 0.5 s, dilation 25% (+15% up for faces).
| Link | Mechanism | Evidence |
|---|---|---|
| L1 | Low thresholds + tiles; candidates ≥0.1 kept for review | PDT Q1 [M] |
| L2 | Every detection ≥ 0.3 belongs to a redacted object (no confirmation) | PDT Q3 [M]: 0 uncovered frames by construction |
| L3 | Gap fill + fragment link + pad + dilation | PDT Q3 [M]: removes 82-95% of flicker events; 8/8 residual inspected were metric artefacts [I] |
| L4 | Head/person fallback boxes where no face track overlaps | PENDING PRC |
| L5 | Min margin 8 px, even-rounded boxes (chroma), fill before encode | PRV §6 [M] (bleed ≤ ~7 px) |
| L6 | Operator review queue + miss-hunting (§11) | [A], V-H |
| L7 | Verify coverage/frames/pts on every render; re-detection on output (§15) | PRV §7 [M] (all 8 faults caught) |
| L8 | Export gate: no unresolved residual hit, no unvisited P0/P1 item | R-15 |

## 8. Default-on redaction (R-07, D3)
Every object from detection, fallback and manual creation starts `redact=true`. Justification: (a) the audit penalises
leaks, not over-redaction (brief, TO §0); (b) with PDT's 76-700 tracks per crowd clip [M], an opt-in design makes every
missed click a leak, while default-on makes every missed click only an over-redaction; (c) operator time then goes to
misses, not confirming hundreds of true positives (MF toil 2). Cost: FP boxes (fabric, lamps, signs, OSD: PDT Q1/Q2 [M])
appear in the output unless switched off; bulk "off" filters exist (§11) and D3 lets the owner choose otherwise.

## 9. Manual "redact this object" (R-08)
1. Operator presses `R` and clicks a face (snaps to any candidate/detection box under the cursor in this frame) or drags a box.
2. Server `POST /api/propagate {n, box}`: (a) **detection-assisted**: link existing detector tracks/candidates that overlap the
   box (IoU ≥ 0.3) and continue through them; (b) between/after detections run OpenCV CSRT (Apple `VNTrackObjectRequest` if
   P11 shows it better) **forward and backward** on source frames until confidence drops, the box jumps > 50% of its size,
   or 10 s; (c) stop points become `track_lost` queue items with a marker on the timeline.
3. Result = object `origin:manual`, keys `prop` every frame (compacted to keys where linear error > 1 px), span padded like
   any track. At a lost marker the operator drags the box and presses `T` to continue propagation from there.
P11 (propagation quality) is **not measured** [A]; it is part of M1-W3 and V-A.

## 10. Person grouping (R-21) — suggestion only
SFace embeddings + average-linkage (cosine ≥ 0.363) + cannot-link for co-occurring tracks (PDT Q3 [M]: 2x fewer units,
but ≥6 of 17 multi-track groups mixed people on small faces). Groups are UI conveniences: "off" on a group opens a sheet
of its tracks' thumbnails; only checked tracks turn off. Turning a group **on** is applied directly (safe direction).

## 11. Risk-ranked review and miss-hunting (R-10)
Operator time goes to the things that can leak. Queue order (each item auto-seeks and loops its frames):
| Prio | Items | Action |
|---|---|---|
| P0 blocking | verify failures; validator residual hits on the draft output (unredacted detection < 90% inside a fill) | add/extend object or mark "not sensitive" with reason |
| P1 must-visit | fallback boxes with no face track; `track_lost`; `long_gap` bridges; objects touching frame edge at span ends; manual objects | accept / fix / `T` continue |
| P2 miss-hunt | candidate clusters (score 0.1-0.3) not covered; frames where a track count drops; scan view | `R` to redact, `Enter` dismiss |
| P3 optional FP cleanup | short low-score tracks (≤2 dets, max < 0.6: ~45% of tracks, PDT Q3 [M]), OSD/text-like plates | bulk off |
Keys: `J/K` next/prev item, `Enter` accept+advance, `D` toggle redact, `R` redact-this, `T` continue tracking, `[ ]` trim span,
`, .` prev/next key, `Space` play, `Alt` 0.25x, `←/→` (±1, Shift ±10), `S` scan view, `G` group sheet, `Z`/`Shift+Z` undo/redo.
Bulk: by class, by filter (score/length/size/edge), by group sheet, "all P3".
**Scan view:** grid of draft-redacted frames (default every 0.5 s, larger thumbnails for crowd segments) with candidate
outlines; clicking a face creates a manual object at that frame and propagates. Tiles are marked visited; export requires
the scan to be completed (or explicitly waived with a reason in the log). Fast scan = 2-4x playback of the draft render.

## 12. Redaction styles (R-11, D4)
`solid` (default; constant colour in YUV, black by default). `pixelate` = ≤4×4 cells per box, 3-bit quantised, plus noise,
over a solid base so no high-frequency source survives (PRV §9.3; TO §2.5); UI shows "cosmetic; still reveals coarse
colour/shape; not reversible by construction but weaker than solid". True Gaussian blur is **not offered** (reversible / multi-frame
super-resolution, TO §2.5). Shape: box default; ellipse COULD (R-32). Preview: CSS overlay live + exact server PNG.

## 13. Audio policy (R-12, D6)
Per video, recorded in `edits.json`: `drop` | `keep` (decode → AAC re-encode, same layout) | `mute` ranges (decode, zero samples,
±150 ms padding, optional tone). Never packet copy (PRV §4). Render exits 3 if undecided; `auto` applies the policy default (drop)
and queues a P1 "audio decision" item. **[M]** muted RMS = 0, unmuted level unchanged; **[A]** sample-accurate A/V sync (~21 ms
AAC priming shift observed, PRV §4). Proxy carries audio (time-stretched for VFR sources: preview only).

## 14. Renderer (R-13, R-14) — PyAV, from PRV renderer A
Decode stream 0 (sw; VT decode optional) → frame `n` → reformat to 4:2:0 (8-bit `yuv420p`, 10-bit `p010le`/`yuv420p10le`)
→ rotate planes 0/90/180/270 (np.rot90; flips/other matrices = exit 4) → fill materialised boxes in YUV → encode with
`frame.pts` and source time base (exact VFR, start offset kept [M]). Interlaced: deinterlace `bwdif` send_frame (frame count
kept) [A]. Encoders: SDR `h264_videotoolbox`, HDR `hevc_videotoolbox` Main10 `hvc1`, bitrate ladder (start: 15 Mb/s 1080p,
45 Mb/s 4K; quality sweep pending, PRV §9.4); `--archival` = libx264 crf 18 / libx265 (D5). VT ≈154 fps 1080p, 46-49 fps 4K60 [M].
Hygiene: new MP4, all streams added before first mux, `fflags/flags +bitexact`, `movflags +faststart`, no metadata/chapters,
colour tags copied, SEI filter. **Open (PRV §9.1):** stripping all SEI drops HDR10 mastering/CLL; implement selective
strip (user-data-unregistered only) or re-inject; until then HDR10 outputs carry a WARN.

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
| Detect, every-frame tiles (faces) / + plates | 3.5 / 6.5 min | ~15 / ~25 min | PDT Q4 [M] / [A] extrapolated |
| Detect, hybrid cadence (faces + plates tiles every 3rd) | ~2.6 min | ~9 min | [A] from PDT per-op [M] |
| Track, grouping | < 0.2 min | < 0.2 min | [A] |
| Render draft/final VT | 0.2 min | ~0.7 min | PRV §3 [M] |
| Verify (i-iv) | ~0.9 min | ~3 min | PRV §6 [M] 35 fps 1080p; 4K [A] |
| Re-detection (v) | PENDING proto-recall | | |
Target R-20 (≤ 5 min/min at 1080p30) is met only with the hybrid cadence [A]; 4K is overnight-batch territory (D9).

## 18. Packaging and deployment (R-18)
Dev Mac (online): `scripts/install_deps.sh` (exists) fetches uv, python-build-standalone 3.12, wheels into `vendor/wheels`,
ffmpeg/ffprobe 9.1 (GPL, ML), models; all SHA-256 pinned in `scripts/deps.lock`. **Gaps:** exiftool currently comes from
another user's Homebrew; vendor Image-ExifTool (pure Perl; selftest checks `/usr/bin/perl`). Install packages into the
standalone interpreter (no venv) so the tree is relocatable [A; verify in P10].
`redact deploy DEST`: requires clean git tree; builds `dist/videoredact-<ver>-<sha>/` (git archive + vendor + models + `SHA256SUMS`
+ `install.sh` + `VERSION`), packs `videoredact-<ver>.tar.gz` (exFAT has no symlinks/permissions and creates `._*` files, TO §2.8;
zstd only if both ends' bsdtar support it, not assumed), and copies tarball + `install.sh` + `SHA256SUMS` to DEST.
`--folder` copies the tree directly for APFS/HFS+ sticks. Target: `bash /Volumes/X/install.sh [~/videoredact]` → verify sums
→ extract → `xattr -dr com.apple.quarantine` → `codesign -v` all Mach-O (ad-hoc re-sign if needed) → `redact selftest`. No root.
Runtime: `bin/redact` runs `vendor/python/bin/python3 -I -m redact` under `sandbox-exec` deny-network-except-loopback (T-01) [A].

## 19. Repo layout, testing, implementation plan
```
bin/redact  redact/{cli.py, job/, media/, detect/, track/, plan/, render/, verify/, review/, deploy/}  ui/{index.html,*.js,*.css}
scripts/{install_deps.sh, deps.lock, requirements.in, smoke_test.sh, sandbox.sb}  tests/{unit/, golden/, corpus/, faults/, e2e/, ui/}
prototypes/ (frozen)  docs/   — gitignored: vendor/ models/ samples/ work/ dist/
```
Testing: pytest unit per package; golden vectors for materialisation run in pytest **and** in the browser self-test; synthetic
nasty corpus generated by `tests/corpus/make_corpus.sh` into `work/` (never committed); PRV fault injection as regression tests;
`@samples` e2e tests on `samples/`; pytest plugin that fails on any non-loopback socket; import-boundary test (verify ↛ render).
| Milestone | Worktree (owned paths) | Depends | Done when |
|---|---|---|---|
| M0 Foundations (1 agent) | `bin/`, `redact/cli.py`, `redact/job/`, `redact/plan/`, `tests/golden/`, `ui/materialize.js` | — | Schemas §5 frozen, golden tests green, audit log + `log --check` |
| M1-W1 Media | `redact/media/`, `tests/corpus/` | M0 | ingest/probe/index/proxy pass V-E refusals + index equality |
| M1-W2 Detect | `redact/detect/` | M0 | registry, YuNet tiles, plate numpy-NMS, candidate cache; fallback per PRC |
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
| D1 | Licence policy | (a) permissive only; (b) non-commercial research weights (SCRFD, RetinaFace-WIDER) allowed for internal use; plate weights with unstated training-data licence (ML); GPL-3 ffmpeg (x264/x265) | (b) for internal use only, with a permissive-only build flag; ask plate author; GPL fine unless the bundle leaves the team. Final call PENDING proto-recall (is the gain worth it?) |
| D2 | Redaction scope | faces only / whole heads incl. backs of heads / persons / plates / screens+documents+text / audio | Faces + heads (fallback boxes redacted by default) + plates; text/screens as review candidates; no whole-person by default |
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
