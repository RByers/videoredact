# render_verify: prototype of the render -> verify stage (not production code)

Findings and recommendation: `docs/research/proto-render-verify.md`.

Toolchain (absolute paths, nothing installed): `/Users/rbagent/code/videoredact/.venv/bin/python` (PyAV 19, numpy, opencv),
`/Users/rbagent/code/videoredact/vendor/bin/{ffmpeg,ffprobe}`, system `exiftool`. Scratch lives in
`/Users/rbagent/code/videoredact/work/proto-render/{in,plans,out,faults}` (gitignored).

| File | Purpose |
|---|---|
| `make_inputs.sh` | Synthesizes nasty inputs a-f (rotation, VFR, HEVC10 HDR tags, metadata kitchen sink, 4K60, B-frames+start offset) |
| `gen_plan.py IN PLAN.json [style]` | Synthetic plan: 3 moving boxes per frame, odd sizes, clipped at edges, gap frames |
| `render.py IN PLAN OUT --impl pyav\|pipe\|drawbox --codec libx264\|libx265\|h264_videotoolbox\|hevc_videotoolbox [--audio drop\|reencode] [--mute 1-2.5]` | Renderer. Default `pyav` (recommended) |
| `verify.py SRC PLAN OUT [--allow-audio]` | Independent verifier, exit 0 = PASS |
| `faults.py` | Injects 8 faults and shows verify.py catches each |
| `run_all.py [impl] [codec]` | Render + verify every input, prints a table |
| `bench.py` | fps / size benchmark across encoders and resolutions |

Plan format: `{"regions":[{"id","style":"solid|pixelate|blur","frames":{"<source frame idx>":[x0,y0,x1,y1]}}]}`.
Frame index = presentation-order index of decoded source frames (0-based). Coordinates are display-oriented pixels
(rotation applied), x1/y1 exclusive.

Quick start:
```
bash make_inputs.sh
P=/Users/rbagent/code/videoredact/.venv/bin/python
$P gen_plan.py $W/in/a_rot90.mp4 $W/plans/a_rot90.json
$P render.py $W/in/a_rot90.mp4 $W/plans/a_rot90.json $W/out/a.mp4 --audio reencode
$P verify.py $W/in/a_rot90.mp4 $W/plans/a_rot90.json $W/out/a.mp4 --allow-audio
```
