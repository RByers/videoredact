"""WS-DETECT: detection stage (CONTRACTS.md §5.6, §8). Pluggable backends: each detector is an adapter with
id, model file, provider and detect(bgr_frame) -> [[x0, y0, x1, y1, score, cls], ...]."""
from __future__ import annotations

import json
import os
import queue
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from ..common import presets
from ..common.jsonio import atomic_write_json, read_json, read_model, sha256_json, write_jsonl_gz
from ..common.log import stage_logger
from ..common.paths import JobPaths
from ..common.progress import (CancelToken, Cancelled, IntegrityError, ProgressFn, StageResult, check_cancel,
                               null_progress)
from ..common.video import iter_frames, to_display_bgr
from ..contracts.models import DetectMeta, DetectorMeta, IndexDoc, Settings
from .backends import create
from .schedule import SCENE_CHANGE_MAD, frame_jobs, full_set_frames, preset_config
from .tiles import TileCache, thumbnail

CHUNK_FRAMES = 30          # checkpoint granularity
CHECKPOINT = "checkpoint.json"
AHEAD = 4                  # frames a detector may run ahead of the slowest one (each pending frame holds its image)


def enabled_detectors(settings: Settings) -> list[str]:
    out = []
    if presets.class_enabled(settings, "face"):
        out.append("scrfd10g")
    if presets.head_fallback(settings):
        out.append("rtmo_head")
    if presets.class_enabled(settings, "plate"):
        out.append("plate_yolov9t")
    if presets.class_enabled(settings, "text"):
        out.append("vision_text")
    return out


THRESHOLDS = {  # det id -> (store, apply); face apply comes from settings.threshold
    "scrfd10g": (presets.FACE_STORE_THRESHOLD, None),
    "rtmo_head": (presets.HEAD_PERSON_THRESHOLD, presets.HEAD_APPLY_THRESHOLD),
    "plate_yolov9t": (presets.PLATE_THRESHOLD, presets.PLATE_THRESHOLD),
    "vision_text": (0.3, 0.3),
}


def _prefetch(source, index: IndexDoc, start: int, q: "queue.Queue", stop: threading.Event) -> None:
    """Decode thread: (n, display BGR) for n >= start, (n, None) for skipped frames, then a sentinel."""
    try:
        for n, fr in iter_frames(source):
            if stop.is_set():
                break
            q.put((n, to_display_bgr(fr, index) if n >= start else None))
        q.put(("end", None))
    except BaseException as e:      # noqa: BLE001 - forwarded to the stage thread
        q.put(("error", e))


class _Writer:
    """Append-only per-detector part files + atomic checkpoint (resume after crash/cancel)."""

    def __init__(self, job: JobPaths, det_ids: list[str], fingerprint: str, log):
        self.job, self.det_ids, self.fp, self.log = job, det_ids, fingerprint, log
        self.parts = {d: job.detect_dir / f"{d}.part.jsonl" for d in det_ids}
        self.ck = job.detect_dir / CHECKPOINT
        self.files = {}
        self.stats: dict = {}

    def resume_point(self) -> int:
        """Next frame to process (0 = fresh). Truncates part files to the last checkpoint."""
        if not self.ck.exists():
            return 0
        try:
            ck = read_json(self.ck)
        except (OSError, ValueError):
            return 0
        if ck.get("fingerprint") != self.fp or set(ck.get("offsets", {})) != set(self.det_ids):
            self.log.info("detect: checkpoint from different settings/preset; starting over")
            return 0
        for d, off in ck["offsets"].items():
            p = self.parts[d]
            if not p.exists() or p.stat().st_size < off:
                return 0
        for d, off in ck["offsets"].items():
            with open(self.parts[d], "r+b") as f:
                f.truncate(off)
        self.stats = ck.get("stats", {})
        return int(ck["next"])

    def open(self, fresh: bool) -> None:
        self.job.detect_dir.mkdir(parents=True, exist_ok=True)
        for d, p in self.parts.items():
            self.files[d] = open(p, "w" if fresh else "a")

    def write(self, det_id: str, n: int, dets: list) -> None:
        self.files[det_id].write(json.dumps({"n": n, "d": dets}, separators=(",", ":")) + "\n")

    def checkpoint(self, next_n: int) -> None:
        offs = {}
        for d, f in self.files.items():
            f.flush()
            os.fsync(f.fileno())
            offs[d] = f.tell()
        atomic_write_json(self.ck, {"fingerprint": self.fp, "next": next_n, "offsets": offs, "stats": self.stats})

    def close(self) -> None:
        for f in self.files.values():
            f.close()
        self.files = {}

    def finalize(self) -> None:
        self.close()
        for d, p in self.parts.items():
            rows = (json.loads(line) for line in open(p) if line.strip())
            write_jsonl_gz(self.job.detections(d), rows)
        for p in self.parts.values():
            p.unlink(missing_ok=True)
        self.ck.unlink(missing_ok=True)


def _run_det(det, cache: TileCache, n: int, thumb: np.ndarray, force: bool, img: np.ndarray, views: tuple,
             subsets: dict) -> tuple[list, float]:
    """Worker thread body: one detector on frame n -> (rounded detections, seconds)."""
    t0 = time.perf_counter()
    cache.new_frame(n, thumb, force=force)
    out = _round(det.detect(img, views, cache=cache, subsets=subsets))
    return out, time.perf_counter() - t0


def _round(dets: list) -> list:
    return [[round(float(d[0]), 1), round(float(d[1]), 1), round(float(d[2]), 1), round(float(d[3]), 1),
             round(float(d[4]), 4), d[5]] for d in dets]


def detect(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None) -> StageResult:
    """Runs the preset's passes (common.presets.PRESETS) on display-space frames (common.video.to_display_bgr):
    SCRFD-10G full/tiles/up2 (CoreML EP), RTMO-m head boxes if head_fallback(settings), plates/text if enabled.
    Uses motion.json cuts + mag to run the full set at cuts and fast motion. Writes detect/<id>.jsonl.gz per
    detector (faces stored from score 0.1) + detect/meta.json. Must checkpoint so a restart resumes (e.g.
    detect/<id>.part.jsonl appended per chunk, renamed at the end). progress(done_frames, n_frames)."""
    log = stage_logger(job, "detect")
    index = read_model(job.index, IndexDoc)
    N = index.n_frames
    if not settings.detect.enabled:          # normally created "skipped"; be safe if called anyway
        log.info("detect disabled in settings: nothing to do")
        return StageResult(outputs=[], stats={"skipped": True})
    cfg = preset_config(settings.preset)
    det_ids = enabled_detectors(settings)
    motion = read_json(job.motion) if job.motion.exists() else None
    full_set = full_set_frames(N, motion["cuts"] if motion else None, motion["mag"] if motion else None,
                               float(cfg.get("full_set_motion_px", 8.0)))
    fp = sha256_json({"preset": settings.preset, "cfg": cfg, "dets": det_ids, "n": N,
                      "motion": bool(motion), "v": 1})
    w = _Writer(job, det_ids, fp, log)
    start = w.resume_point()
    w.open(fresh=start == 0)
    t_start = time.time()
    log.info("detect: preset %s, detectors %s, %d frames %dx%d, %s, resume at %d", settings.preset, det_ids, N,
             index.width, index.height, "motion.json" if motion else "no motion.json", start)
    dets = {}
    lanes = int(cfg.get("lanes", 1))
    try:
        for d in det_ids:
            kw = {"lanes": lanes} if d == "scrfd10g" else {}
            dets[d] = create(d, **kw)
            log.info("detector %s on %s%s", d, dets[d].provider,
                     f" ({dets[d].accel.upper()})" if getattr(dets[d], "accel", "cpu") != "cpu" else "")
    except Exception:
        w.close()
        raise
    rects = {(d, v): dets[d].tile_rects(index.width, index.height, 2 if v == "up2" else 1)
             for d in det_ids for v in ("tiles", "up2")}
    skip_static = bool(cfg.get("skip_static", False))
    caches = {d: TileCache(enabled=skip_static) for d in det_ids}   # keys are per detector: same as one cache
    det_time = {d: 0.0 for d in det_ids}
    frames_run = {d: int(w.stats.get("frames_run", {}).get(d, 0)) for d in det_ids}
    det_time.update({d: float(w.stats.get("det_time", {}).get(d, 0.0)) for d in det_ids})
    q: queue.Queue = queue.Queue(maxsize=4)
    stop = threading.Event()
    th = threading.Thread(target=_prefetch, args=(job.source(), index, start, q, stop), daemon=True)
    th.start()
    # One worker thread per detector (ORT releases the GIL): the detectors of a frame run concurrently, and each
    # may run up to AHEAD frames ahead of the slowest. Every detector still sees its frames in order (its own
    # TileCache), and results are written/checkpointed strictly in frame order, so the output is unchanged.
    workers = {d: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"detect-{d}") for d in det_ids}
    pending: deque = deque()              # (n, {det_id: future}) in frame order
    n_seen = 0
    prev_thumb = None
    t_prog = 0.0
    n_full_set = 0

    def finish(n: int, futs: dict) -> None:
        nonlocal t_prog
        for d, f in futs.items():
            out, dt = f.result()
            det_time[d] += dt
            frames_run[d] += 1
            w.write(d, n, out)
        if (n + 1) % CHUNK_FRAMES == 0:
            w.stats = {"frames_run": frames_run, "det_time": det_time}
            w.checkpoint(n + 1)
        now = time.monotonic()
        if now - t_prog > 0.5:
            progress(n + 1, N, f"detect {n + 1}/{N}")
            t_prog = now

    try:
        while True:
            n, img = q.get()
            if n == "end":
                break
            if n == "error":
                raise img
            n_seen = n + 1
            if img is None:
                continue
            try:
                check_cancel(cancel)
            except Cancelled:      # finish the frames already submitted: same part files/checkpoint as before
                while pending:
                    finish(*pending.popleft())
                raise
            th_img = thumbnail(img)
            fs = "cut" if n == start else full_set.get(n, False)
            if motion is None and prev_thumb is not None and th_img.shape == prev_thumb.shape:
                if float(np.abs(th_img - prev_thumb).mean()) > SCENE_CHANGE_MAD:
                    fs = "cut"
            prev_thumb = th_img
            n_full_set += bool(fs)
            futs = {d: workers[d].submit(_run_det, dets[d], caches[d], n, th_img, bool(fs), img, views, subsets)
                    for d, (views, subsets) in frame_jobs(n, cfg, det_ids, rects, fs).items()}
            pending.append((n, futs))
            while pending and (len(pending) > AHEAD or all(f.done() for f in pending[0][1].values())):
                finish(*pending.popleft())
        while pending:
            finish(*pending.popleft())
    except BaseException:
        stop.set()
        try:                       # leave a resumable checkpoint at the last chunk boundary
            for _, futs in pending:
                for f in futs.values():
                    f.cancel()
            for ex in workers.values():
                ex.shutdown(wait=True)
            w.close()
        finally:
            for d in dets.values():
                d.close()
        raise
    finally:
        stop.set()
        for ex in workers.values():
            ex.shutdown(wait=True)
    th.join(timeout=5)
    for d in dets.values():
        d.close()
    if n_seen != N:
        w.close()
        raise IntegrityError(f"detect decoded {n_seen} frames, index has {N}")
    w.finalize()
    el = time.time() - t_start
    metas = []
    for d in det_ids:
        a = dets[d]
        store, apply = THRESHOLDS[d]
        metas.append(DetectorMeta(id=d, model=presets.MODELS[a.model_id]["file"] if a.model_id else "Vision",
                                  sha256=presets.MODELS[a.model_id]["sha256"] if a.model_id else "",
                                  classes=list(a.classes), provider=a.provider, store_threshold=store,
                                  apply_threshold=apply if apply is not None else settings.threshold,
                                  frames_run=frames_run[d],
                                  ms_per_frame=round(1000 * det_time[d] / max(1, frames_run[d]), 1)))
    processed = N - start
    stats = {"elapsed_s": round(el, 1), "ms_per_frame": round(1000 * el / max(1, processed), 1),
             "resumed_at": start, "full_set_frames": n_full_set,
             "tile_cache_hits": sum(c.hits for c in caches.values()),
             "tile_cache_misses": sum(c.misses for c in caches.values()), "lanes": lanes, "preset_cfg": cfg,
             "accel": {d: a.accel for d, a in dets.items() if hasattr(a, "accel")}}
    atomic_write_json(job.detect_meta, DetectMeta(preset=settings.preset, n_frames=N, detectors=metas,
                                                  elapsed_s=round(el, 1), stats=stats))
    log.info("detect done: %.1f s (%.0f ms/frame), full-set frames %d, tile cache %d hits / %d misses", el,
             stats["ms_per_frame"], n_full_set, stats["tile_cache_hits"], stats["tile_cache_misses"])
    progress(N, N, "detect done")
    return StageResult(outputs=["detect/meta.json"] + [f"detect/{d}.jsonl.gz" for d in det_ids],
                       stats={k: v for k, v in stats.items() if k != "preset_cfg"})
