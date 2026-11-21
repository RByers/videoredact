# Prototype: review UI core interaction (frame-accurate box overlay)

Code: `prototypes/review_ui/` (README there). Throwaway prototype; synthetic tracks (Lissajous motion + jitter), not real detections.

## What was built
- `make_proxy.py`: source -> H.264 MP4 proxy (ffmpeg decode with autorotate, scaled to <=1920x1080, bt709, `-bf 0 -g 12`
  or `--gop 1` all-intra, CFR from the source's average rate as an exact rational, exactly one proxy frame per decoded
  source frame via `-fps_mode passthrough`), `frames.json` (idx -> source pts), `meta.json`, fake `tracks.json`.
  A 24-bit frame-index barcode (+ black/white reference cells) is burnt into the top-left for testing.
- `server.py`: FastAPI, hand-written HTTP Range for the video (works in Chrome and Safari), tracks GET/PUT, per-object
  thumbnail crops (cv2 from the proxy), self-test report sink. 127.0.0.1 only.
- `static/`: video + DOM overlay (one absolutely positioned div per object), timeline with one row per object, sidebar with
  thumbnails + bulk class enable/disable/style, review (outlines+labels) vs preview (solid fill / `backdrop-filter` blur).
- Tracks are in SOURCE pixels; overlay scales by `displayedWidth/src_w`. Verified on 3840x2160 source -> 1920x1080 proxy:
  a 275 px source box renders at 275 px after dividing by the scale; edits at display scale 0.197 round-trip into source pixels.
  Rotation: a clip tagged rotate=90 produced a baked, swapped-dimension (1080x1920) proxy and swapped `src_w/src_h`.
  (Visual orientation of a rotated clip was not eyeballed; only the dimensions were checked.)

## Frame accuracy: measured
Truth = barcode decoded from `drawImage(video)` pixels. "Overlay" = frame index the app had selected when the frame was presented.
Seek = `currentTime=(n+0.5)/F`, wait `seeked` + rVFC. Index = `round(mediaTime*F)`. 100 random seeks, 200 steps (150 fwd, 50 back),
playback 6 s at 1x and 4 s at 0.25x (every rVFC callback checked). Mismatch = displayed frame differs from expected/mapped.

| Browser / clip | Paused seek | Frame-step | Playback 1x (frames checked) | Overlay vs displayed |
|---|---|---|---|---|
| Chrome 157, 1080p29.97 GOP12 | 0/100 | 0/200 | 0/183, 0 skipped | 0 |
| Chrome 157, 1080p all-intra | 0/100 | 0/200 | 0/183 | 0 |
| Chrome 157, 4K->1080p60 GOP12, 50 objs | 0/100 | 0/200 | 0/362 | 0 |
| Chrome 157, portrait 1080x1920 | 0/100 | 0/200 | 0/184 | 0 |
| Safari 27.2, 1080p29.97 GOP12 | 0/100 | 0/200 | 0/172 (9 callbacks skipped) | 0 |
| Safari 27.2, 4K->1080p60, 50 objs | 0/100 | 0/200 | 0/321 (38 skipped) | 0 |

Mismatch rate was 0 in every measured cell (so only an upper bound of roughly 1/100 for seeks, 1/200 for steps, 1/200 playback frames).
Max |mediaTime*F - frame| was 2e-5 frames: `mediaTime` is exact (n/F), so `round()` is safe with huge margin.
Notes:
- **Seeking to the exact frame start `t=n/F` is NOT safe**: GOP12 landed on frame n-1 in 39% (Chrome 1080p), 32% (Chrome 4K, portrait), 66-68% (Safari).
  The all-intra proxy showed 0/99 in Chrome at the boundary. Always aim at the frame middle `(n+0.5)/F`.
- Safari playback: rVFC callbacks were skipped (up to ~12% at 60 fps) while the test also read back pixels each callback; frames shown
  were still always the frame the overlay selected, because the overlay is driven by `mediaTime` of whatever was presented.
  The skips are callback coalescing, not frame drops (`droppedVideoFrames` = 0); skipped frames only matter if they would matter for a "visited frames" audit.
- One test run had an 8 s seek timeout on the first far seek of a cold 56 MB 4K file (range fetch); it was excluded and not reproduced after caching (test-harness timeouts are reported separately in the JSON).
- Not measured: Firefox (installed, not driven), Chrome on a different machine/GPU, VFR sources directly (the proxy normalises to CFR), non-stamped
  real-world content with film grain, long (>10 min) proxies, memory use.

## Performance (50 boxes, 4K source, 1080p60 proxy, Chrome 157 in a ~1280x650 pane; Safari similar window)
| Mode (all 50 visible) | render ms mean/p95 (Chrome) | presented fps Chrome / Safari | dropped Chrome |
|---|---|---|---|
| review outlines | 0.23 / 0.4 | 59.7 / 52.8 | 4 of ~390 |
| preview solid | 0.21 / 0.4 | 60.2 / 52.4 | 4 |
| preview blur (`backdrop-filter`) | 0.27 / 0.5 | 40.3 / 53.0 | 103 |
DOM overlay JS cost is negligible (<0.5 ms). `backdrop-filter` on 50 boxes costs Chrome GPU time (60 -> 40 fps); acceptable for preview but
use solid fill for review, and prefer pre-blurred server-rendered preview for exact look. Safari figures are under a test that also decoded pixels each frame.

## What worked / failed
- Worked: rVFC `mediaTime` as the single source of truth for which frame is displayed; index-aligned CFR proxy; seeking to frame middle;
  barcode-in-pixels as ground truth (cheap, OCR-free, reliable after H.264 at crf 18 with 20 px cells); index-based overlay driven in the same rVFC callback as presentation.
- Failed/footguns: seeking to `n/F`; trusting `currentTime` for display (it ran ahead of the presented frame during playback); a seek to the already-shown time may emit no rVFC (needs a timeout/guard); `video.currentTime` equality tests.
- Not needed so far: WebCodecs. Keep in reserve; the proxy approach met 0 mismatches in both browsers.
- Intermediate JPEG thumbnails via cv2 seeking in a GOP12 proxy are fine; cv2 `CAP_PROP_POS_FRAMES` was frame-exact on this clip but is not guaranteed in general.

## Recommended architecture
1. Per source: proxy (CFR, `-bf 0 -g 12`, <=1080p, rotation baked) + `frames.json`; ALL data addressed by frame index and source-pixel coords; the UI never sees pts.
2. Vanilla ES modules, DOM (or one canvas if >200 boxes) overlay, single rVFC loop updating overlay for `round(mediaTime*F)`.
3. Tracks stored as base detections (immutable) + operator layer (keys, span, enabled, style, manual). Export = base + operator layer rendered by the same code as the final renderer.
4. Preview of the real result by server-rendered frame (PNG) on demand for the exact pixel look; CSS fill/blur is only a visual proxy.

## Edit semantics (prototyped)
- Effective box(f) = base(f) + corr(f). Dragging/resizing on a paused frame writes a keyframe (delta vs base) at f; corr is linearly interpolated
  between keyframes and held constant before the first / after the last. Rationale: tracker drift is a smooth offset, so one correction typically fixes the rest of the track.
- Shift+drag = single-frame fix: pins neighbour frames at their prior correction so only frame f changes.
- Span ends are draggable (extend holds the nearest base box; also `[`/`]` hotkeys). Click box/row = toggle redaction. Backspace on an object clears its keyframes; on manual objects deletes.
- Manual box: constant box over 90 frames by default; then fix with keys/span. Suggest tracker-assisted propagation (run the tracker forward from the manual box) as the real implementation.
- Open: should a manual keyframe also nudge the track's size only or both (currently both). A "reset to detected" and per-key undo are missing; need undo/redo stack.

## Keyboard-driven review flow (ideas to minimise toil)
- Queue of "attention items" sorted by risk (low confidence, track births/deaths, large jumps, overlapping boxes, unredacted detections from the validation pass); `J/K` next/prev item, auto-seek to the start of the item.
- Default-decide: every object redacted; the operator only presses `D` for the exceptions, `Enter` to accept an item and advance.
- `,`/`.` jump between keyframes / span edges; `[`/`]` trim span at playhead; `Shift+arrows` coarse step; hold `Alt` for 0.25x playback; `Tab` cycles objects visible on the current frame (currently cycles all).
- Bulk by class/identity (e.g. "disable all `text`", merge two tracks of the same person); thumbnails to judge identity.
- Always-on "gap" strip on the timeline: frames with zero boxes where detectors had earlier hits.
- Undo/redo, autosave every edit, per-frame "reviewed" ticks and a final "N frames never visited at 1x" gate.

## Risks
- Safari rVFC skipping during heavy callbacks: keep the callback cheap, never decode pixels in production.
- Browser-specific H.264 seek behaviour: boundary seeks differ per browser; re-run `?selftest=1` on each target browser/OS version, and on every proxy-encoder change (GOP, profile, timescale).
- CFR normalisation assumes the source's average rate; badly VFR sources need duplicated/dropped proxy frames and a frame map beyond 1:1 (the tool currently passes all decoded frames 1:1 and stretches time).
- Proxy and source can drift if the final renderer decodes differently (e.g. hardware vs software decoder, frame dropping at start); validate the proxy frame count against the final decode count and fail hard on mismatch.
- Blur preview is approximate (CSS blur != final filter). Large 4K/60 source proxies take ~1 x realtime to encode here; disk size 56 MB / 10 s at crf 18.
- Prototype gaps: no undo, no multi-select, no touch support, no auth token, tracks JSON dense (50 objs x 600 frames = 0.7 MB; fine, but use keyframes/RLE for hour-long files).
