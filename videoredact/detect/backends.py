"""Pluggable detector backends (ARCHITECTURE §7). An adapter has an `id` (detections file name, C§5.6), the model
file + sha256 (common.presets.MODELS, checked at load), the provider it actually runs on, and
`detect(bgr, views) -> [[x0, y0, x1, y1, score, cls], ...]` in display px of the frame it was given.

ONNX Runtime sessions prefer the CoreML EP (GPU + ANE) and fall back to CPU per model automatically when CoreML
cannot load or run the model (the fallback is logged and recorded in detect/meta.json `provider`)."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from ..common.paths import model_path
from ..common.presets import MODELS

log = logging.getLogger("videoredact.detect")

_SHA_OK: dict[str, str] = {}
_LOCK = threading.Lock()


class ModelError(RuntimeError):
    pass


def check_model(model_id: str) -> Path:
    """Path of a registered model; verifies the sha256 once per process (ModelError if missing or altered)."""
    m = MODELS[model_id]
    p = model_path(m["file"])
    if not p.exists():
        raise ModelError(f"model {m['file']} not found in {p.parent} (run scripts/install_deps.sh)")
    with _LOCK:
        if _SHA_OK.get(model_id) != str(p):
            h = hashlib.sha256()
            with open(p, "rb") as f:
                while chunk := f.read(1 << 22):
                    h.update(chunk)
            if h.hexdigest() != m["sha256"]:
                raise ModelError(f"model {m['file']} sha256 mismatch")
            _SHA_OK[model_id] = str(p)
    return p


def coreml_cache_dir() -> Optional[str]:
    """Compiled-CoreML-model cache (speeds up session creation); inside the work root, never in the repo."""
    try:
        from ..common.paths import work_root
        d = work_root() / "cache" / "coreml"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)
    except OSError:
        return None


def ort_session(model: Path | bytes, provider: str = "coreml", threads: int = 0, warmup: Optional[dict] = None,
                label: str = "", coreml: Optional[dict] = None, cpu_fallback: bool = True) -> tuple["object", str]:
    """Create an InferenceSession. provider "coreml" tries the CoreML EP (MLProgram, ALL compute units; `coreml`
    overrides those EP options, e.g. {"ModelFormat": "NeuralNetwork"} for the Neural Engine) and verifies it with one
    warm-up run on `warmup` feeds; any failure -> CPU session (logged), or (None, "") with cpu_fallback=False so the
    caller can try other CoreML options first. Returns (session, "CoreML"|"CPU").
    VIDEOREDACT_FORCE_CPU=1 forces CPU everywhere (debugging, P13 comparisons)."""
    import onnxruntime as ort
    src = model if isinstance(model, bytes) else str(model)
    use_coreml = provider == "coreml" and os.environ.get("VIDEOREDACT_FORCE_CPU") != "1" \
        and "CoreMLExecutionProvider" in ort.get_available_providers()
    cache = coreml_cache_dir() if use_coreml else None
    if cache and isinstance(model, bytes):
        # In-memory (edited) models: write them to a content-named file so the CoreML compile cache, which is
        # keyed by model path, applies (compiling the RTMO backbone takes ~10 s; a cached load well under 1 s).
        try:
            p = Path(cache) / "models" / f"{label or 'model'}-{hashlib.sha256(model).hexdigest()[:16]}.onnx"
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".tmp")
                tmp.write_bytes(model)
                tmp.replace(p)
            src = str(p)
        except OSError:
            pass

    def make(provs):
        so = ort.SessionOptions()
        so.log_severity_level = 4        # EP failures are handled (and logged) by the adapters
        if threads:
            so.intra_op_num_threads = threads
        return ort.InferenceSession(src, so, providers=provs)

    if use_coreml:
        opts = {"ModelFormat": "MLProgram", "MLComputeUnits": "ALL", **(coreml or {})}
        if cache and not isinstance(src, bytes):
            opts["ModelCacheDirectory"] = cache
        try:
            s = make([("CoreMLExecutionProvider", opts), "CPUExecutionProvider"])
            if warmup is not None:
                s.run(None, warmup)
            if "CoreMLExecutionProvider" in s.get_providers():
                return s, "CoreML"
        except Exception as e:      # noqa: BLE001 - any EP failure means "use CPU"
            log.warning("CoreML EP (%s) failed for %s (%s: %s); %s", opts.get("ModelFormat"), label,
                        type(e).__name__, str(e)[:200], "falling back to CPU" if cpu_fallback else "trying the next option")
        if not cpu_fallback:
            return None, ""
    return make(["CPUExecutionProvider"]), "CPU"


class SessionPool:
    """N sessions of one model; run() borrows a free one, so up to N threads infer concurrently (P13: two CoreML
    sessions of SCRFD give ~1.3x the tile throughput of one; a third adds nothing. With the static-shape model the
gain is ~15 %: the second lane overlaps one tile's numpy pre/post-processing with the other's inference)."""

    def __init__(self, sessions: list):
        import queue
        self.sessions = sessions
        self.free: "queue.Queue" = queue.Queue()
        for s in sessions:
            self.free.put(s)
        self._ex = None

    def run(self, feeds: dict):
        s = self.free.get()
        try:
            return s.run(None, feeds)
        finally:
            self.free.put(s)

    def map(self, fn, items: list) -> list:
        """[fn(x) for x in items], concurrently over the pool's sessions when it has more than one."""
        if len(self.sessions) <= 1 or len(items) <= 1:
            return [fn(x) for x in items]
        if self._ex is None:
            from concurrent.futures import ThreadPoolExecutor
            self._ex = ThreadPoolExecutor(max_workers=len(self.sessions), thread_name_prefix="detect-lane")
        return list(self._ex.map(fn, items))

    def close(self) -> None:
        if self._ex is not None:
            self._ex.shutdown(wait=False)
            self._ex = None


def run_tiles(rects: list, fn, cache, key: str, pool: SessionPool | None) -> list[list]:
    """Run fn(rect) -> dets (frame coords) for every tile, re-using cached detections of unchanged tiles."""
    out: list[list] = []
    todo = []
    for r in rects:
        hit = cache.lookup(key, r) if cache is not None else None
        if hit is None:
            todo.append(r)
        else:
            out += hit
    res = pool.map(fn, todo) if pool is not None else [fn(r) for r in todo]
    for r, d in zip(todo, res):
        if cache is not None:
            cache.store(key, r, d)
        out += d
    return out


class Detector:
    """Base adapter. Subclasses set id/model_id/classes and implement detect(bgr, views, cache)."""
    id: str = ""
    model_id: str = ""
    classes: tuple[str, ...] = ()
    provider: str = "CPU"
    store_threshold: float = 0.1

    def detect(self, bgr: np.ndarray, views: tuple[str, ...] = ("full",), cache=None) -> list[list]:
        raise NotImplementedError

    def close(self) -> None:
        pass


REGISTRY: dict[str, Callable[..., Detector]] = {}


def register(det_id: str):
    def deco(factory):
        REGISTRY[det_id] = factory
        return factory
    return deco


def create(det_id: str, **kw) -> Detector:
    if det_id not in REGISTRY:
        from . import plates, rtmo, scrfd, text  # noqa: F401  (registration side effects)
    return REGISTRY[det_id](**kw)
