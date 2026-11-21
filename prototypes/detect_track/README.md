# detect -> track de-risking prototype (throwaway)

Quick experiments behind `docs/research/proto-detect-track.md`. Not production code: no tests,
hard-coded paths, minimal error handling. Own code only (numpy/scipy/OpenCV/onnxruntime/pyobjc),
no AGPL dependencies. Nothing new was installed.

Paths are fixed in `common.py`: toolchain and models from the main checkout
(`/Users/rbagent/code/videoredact/{.venv,models,samples}`), all output under
`/Users/rbagent/code/videoredact/work/proto-detect/` (override with `PROTO_WORK`).

```sh
PY=/Users/rbagent/code/videoredact/.venv/bin/python
cd prototypes/detect_track
$PY smoke.py                      # every detector on one frame
# Q1 face recall
$PY study_faces.py                # ~44 frames x 6 variants -> faces/clusters.json + annotated JPEGs
$PY review_sheets.py              # chip sheets (<key>_chips.jpg) + overviews for by-eye review
$PY score_faces.py review_faces.json --ythr 0.5   # table from the hand-written review notes
# Q2 plates
$PY study_plates.py               # ~20 frames, full vs tiles, CoreML vs CPU
# Q3 tracking
$PY detect_cache.py portrait_nyc_protest_1080x1920.webm 0 0 Yt+Vf   # every-frame detections -> cache/*.json
$PY track.py <cache.json>         # tracker + leak prevention, prints metrics, writes tracks/*.tracks.json
MIN_SCORE=0.6 $PY track.py <cache.json>   # same on confident detections only
$PY flicker_examples.py <cache.json>      # renders remaining "flicker" events to eyeball
$PY embed.py <cache.json>         # SFace person clustering + persons_<clip>.jpg
# Q4 throughput (run alone)
$PY bench.py [decode|detect|all]
```

Variant codes: `Yf` YuNet full frame (long side <= 1280), `Yt` + native 640 px tiles (25% overlap),
`Yu` + 2x-upscaled 320 px tiles, `Vf` Apple Vision `VNDetectFaceRectanglesRequest` rev 3 full frame,
`Vt`/`Vu` + 640/320 px tiles. `H` = `VNDetectHumanRectanglesRequest`.

Files: `common.py` (decode incl. SAR fix, detectors, tiling, NMS), `track.py` (ByteTrack-style
tracker, gap interpolation, padding, dilation, duplicate merge, fragment linking, flicker metric,
JSON export), `review_faces.json` (by-eye review notes used for the Q1 table).

Known issues: ORT CoreML EP throws on the plate model's end2end NMS when there are zero candidates;
`Plates` falls back to a CPU session for that call. PyAV prints duplicate-class warnings because both
`av` and `cv2` wheels bundle libavdevice (harmless here, but pick one FFmpeg in the product).
