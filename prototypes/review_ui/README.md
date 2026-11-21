# Review UI prototype (de-risking, not production)

Frame-accurate redaction-box overlay on a `<video>` with direct manipulation. Vanilla JS, no network assets.

Run (one command; builds proxy + fake tracks on first use, then serves 127.0.0.1:8701):

    ./run.sh /path/to/video.mp4 [outdir] [port] [--objects 50 --max-seconds 10 --gop 12]

Pieces: `make_proxy.py` (proxy.mp4 + frames.json + meta.json + tracks.json), `server.py` (FastAPI, HTTP Range,
tracks GET/PUT, thumbnails), `static/` (app.js UI, selftest.js accuracy/perf test).
Proxy frames carry a 24-bit frame-index barcode (top-left) unless `--no-stamp`.

Keys: Left/Right step (Shift = 10), Space play, P preview/review, D toggle selected, Tab/Shift+Tab next object,
`[` `]` set span start/end here, `,` `.` prev/next keyframe/span edge, N draw box, Backspace reset keys (delete manual),
Ctrl/Cmd+S save. Mouse: click box = toggle redaction + select; drag = move; corner handles = resize (this becomes a
keyframe, offset interpolated to neighbours, held beyond the ends); Shift+drag = this frame only; drag span handles on timeline.
Saves go to `<outdir>/tracks.edited.json` (original `tracks.json` untouched).

Self-test: open `http://127.0.0.1:8701/?selftest=1&tag=mybrowser[&perf=1]`; results appear on screen and are POSTed to
`<outdir>/selftest-<tag>.json`. See docs/research/proto-review-ui.md.
