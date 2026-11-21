"""WS-DETECT: on-machine benchmark -> <work>/calibration.json (CONTRACTS.md §5.9; ETA model in common.eta)."""
from __future__ import annotations

import datetime as dt
import platform
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np

from ..common.eta import default_calibration, save_calibration
from ..common.jsonio import atomic_write_bytes
from ..common.paths import tool
from ..common.presets import PRESETS
from ..common.progress import CancelToken, ProgressFn, check_cancel, null_progress
from ..contracts.models import Calibration

BENCH_FRAMES = 6            # frames per measured view (after one warm-up)
SYNTH_SECONDS = 2


def machine_name() -> str:
    try:
        cpu = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
        mem = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True)) // 2**30
        return f"{cpu}, {mem} GB, macOS {platform.mac_ver()[0]}"
    except (OSError, subprocess.CalledProcessError, ValueError):
        return platform.platform()


def synth_clip(path: Path, seconds: int = SYNTH_SECONDS) -> Path:
    """1080p30 H.264 test clip (ffmpeg testsrc2: every tile changes, i.e. worst case for the static-tile skip)."""
    subprocess.run([tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=size=1920x1080:rate=30:duration={seconds}", "-c:v", "libx264", "-preset",
                    "veryfast", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _frames(sample: Path, k: int) -> list[np.ndarray]:
    from ..common.video import iter_frames
    out = []
    for n, fr in iter_frames(sample):
        if n % 5 == 0:
            out.append(fr.to_ndarray(format="bgr24"))
        if len(out) >= k:
            break
    return out


def _time_view(det, frames: list, view: str) -> float:
    det.detect(frames[0], (view,))                       # warm-up (CoreML compile/caches)
    t = time.perf_counter()
    for f in frames[1:]:
        det.detect(f, (view,))
    return (time.perf_counter() - t) / max(1, len(frames) - 1)


def view_rates(preset: str) -> dict[tuple[str, str], float]:
    """Expected fraction of frames (or tiles) each (detector, view) runs at for a preset (staggered tiles run
    1/every of the tiles on every frame = the same average cost), plus ~3 % full-set frames."""
    from ..detect.schedule import PASSES, preset_config
    cfg = preset_config(preset)
    out = {}
    for d, (sec, views) in PASSES.items():
        for v, key in views.items():
            every = int(cfg.get(sec, {}).get(key, 0) or 0)
            out[(d, v)] = 0.0 if every <= 0 else min(1.0, 1.0 / every + 0.03 * (1 - 1.0 / every))
    return out


def calibrate(work: Path, sample: Path | None = None, progress: ProgressFn = null_progress,
              cancel: CancelToken | None = None) -> Calibration:
    """Time each preset's detect passes (+ head/plate/text extras), motion, and the proxy/render encoders on
    ~30 frames of `sample` (default: a synthetic 1080p clip generated with ffmpeg) and save calibration.json
    (source="bench", seconds per Mpx-frame) via common.eta.save_calibration. Must finish in < 3 min. Also the
    home of the P13 throughput experiments (CPU/CoreML concurrency, batching, static-tile skip)."""
    from ..detect.backends import create
    t_start = time.time()
    steps, step = 12, [0]

    def tick(msg: str) -> None:
        step[0] += 1
        progress(step[0], steps, msg)
        check_cancel(cancel)

    with tempfile.TemporaryDirectory(prefix="vr-bench-") as td:
        src = Path(sample) if sample else synth_clip(Path(td) / "bench.mp4")
        tick("decoding sample")
        frames = _frames(src, BENCH_FRAMES + 1)
        h, w = frames[0].shape[:2]
        mpx = w * h / 1e6
        # --- decode + display conversion (per frame)
        from ..common.video import iter_frames
        t = time.perf_counter()
        nd = 0
        for n, fr in iter_frames(src):
            fr.to_ndarray(format="bgr24")
            nd += 1
            if nd >= 30:
                break
        decode_s = (time.perf_counter() - t) / max(1, nd)
        tick("motion")
        # --- motion (per frame)
        from ..motion import analyse_frames, analysis_scale
        import cv2
        s = analysis_scale(w, h)
        small = [cv2.resize(f, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA) for f in frames]
        t = time.perf_counter()
        analyse_frames(small * 3, s)
        motion_s = (time.perf_counter() - t) / (3 * len(small)) + decode_s
        # --- detector views
        timings: dict[tuple[str, str], float] = {}
        providers = {}
        for det_id, views, kw in (("scrfd10g", ("full", "tiles", "up2"), {"lanes": 2}),
                                  ("rtmo_head", ("full", "tiles"), {}),
                                  ("plate_yolov9t", ("full", "tiles"), {}),
                                  ("vision_text", ("full",), {})):
            try:
                det = create(det_id, **kw)
            except Exception as e:      # noqa: BLE001 - a missing optional backend must not fail the bench
                providers[det_id] = f"unavailable: {type(e).__name__}"
                for v in views:
                    tick(f"{det_id} unavailable")
                continue
            providers[det_id] = det.provider
            for v in views:
                fr = frames if v != "up2" else frames[:3]        # up2 is slow: 2 timed frames
                timings[(det_id, v)] = _time_view(det, fr, v)
                tick(f"{det_id} {v}")
            det.close()
        # --- encoders (proxy / render): VideoToolbox H.264 of the sample
        tick("encoder")
        enc_s = _encode_time(src, Path(td))
    cal = default_calibration()
    cost = {p: dict(c) for p, c in cal.cost.items()}
    extra = dict(cal.extra_cost)
    det_scale = 1.0 / mpx
    for p in PRESETS:
        r = view_rates(p)
        face = sum(r[("scrfd10g", v)] * timings.get(("scrfd10g", v), 0.0) for v in ("full", "tiles", "up2"))
        cost[p]["detect"] = round((face + decode_s + 0.004) * det_scale, 5)
        extra[f"head_{p}"] = round(sum(r[("rtmo_head", v)] * timings.get(("rtmo_head", v), 0.0)
                                       for v in ("full", "tiles")) * det_scale, 5)
        extra[f"plate_{p}"] = round(sum(r[("plate_yolov9t", v)] * timings.get(("plate_yolov9t", v), 0.0)
                                        for v in ("full", "tiles")) * det_scale, 5)
        cost[p]["motion"] = round(motion_s * det_scale, 6)
        if enc_s:
            cost[p]["render"] = round((enc_s + decode_s) * 1.3 * det_scale, 6)
            cost[p]["ingest"] = round((enc_s + 2 * decode_s) * det_scale, 6)
    extra["text"] = round(timings.get(("vision_text", "full"), 0.0) / max(1, PRESETS["balanced"]["text"]["every"])
                          * det_scale, 6)
    out = Calibration(created=dt.datetime.now().astimezone().isoformat(timespec="seconds"), source="bench",
                      machine=machine_name(), cost=cost, extra_cost=extra, per_file_s=dict(cal.per_file_s),
                      copy_bytes_per_s=cal.copy_bytes_per_s)
    save_calibration(work, out)
    # per-view timings for diagnosis (not a contract document; kept out of the work-root top level)
    atomic_write_bytes(work / "cache" / "bench_detail.json",
                       _detail_json(timings, providers, decode_s, motion_s, enc_s, w, h, time.time() - t_start).encode())
    progress(steps, steps, "calibration saved")
    return out


def _encode_time(src: Path, td: Path) -> float | None:
    """Seconds per frame for decode + h264_videotoolbox encode (falls back to libx264 ultrafast)."""
    for codec in ("h264_videotoolbox", "libx264"):
        out = td / f"enc_{codec}.mp4"
        cmd = [tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-frames:v", "60",
               "-an", "-c:v", codec] + (["-b:v", "8M"] if codec != "libx264" else ["-preset", "ultrafast"]) + \
              [str(out)]
        t = time.perf_counter()
        r = subprocess.run(cmd, capture_output=True)
        if r.returncode == 0:
            return (time.perf_counter() - t) / 60
    return None


def _detail_json(timings, providers, decode_s, motion_s, enc_s, w, h, elapsed) -> str:
    import json
    return json.dumps({"schema": "videoredact.calibration_detail/1", "width": w, "height": h,
                       "ms_per_view": {f"{d}:{v}": round(1000 * t, 1) for (d, v), t in timings.items()},
                       "providers": providers, "decode_ms": round(1000 * decode_s, 2),
                       "motion_ms": round(1000 * motion_s, 2), "encode_ms": round(1000 * enc_s, 2) if enc_s else None,
                       "preset_ms_per_frame": {p: round(1000 * sum(view_rates(p)[k] * timings.get(k, 0.0)
                                                                   for k in view_rates(p)
                                                                   if k[0] in ("scrfd10g",)
                                                                   or (k[0] == "rtmo_head"
                                                                       and PRESETS[p]["head"]["default_on"])), 1)
                                               for p in PRESETS},
                       "elapsed_s": round(elapsed, 1)}, indent=1)
