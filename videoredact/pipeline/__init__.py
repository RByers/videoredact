"""WS-SERVER: stage orchestration, persistent queue and worker (CONTRACTS.md §3, §7).

run_stage() is the ONE way a stage is executed (CLI, worker, tests). M0 ships a minimal working version;
WS-SERVER owns and extends it (queue, worker loop, recovery, ETA hooks). Stage packages are called only through
common.jobs.stage_function(stage) with the frozen signature.
"""
from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

from ..common import eta
from ..common.jobs import load_job, stage_function, update_job
from ..common.jsonio import atomic_write_json, sha256_file
from ..common.log import audit_append, now_iso, stage_logger
from ..common.paths import JobPaths
from ..common.progress import Cancelled, CancelToken, FileCancel, ProgressFn, StageError, StageResult
from ..contracts.models import SATISFIED, STAGE_DEPS, STAGES, BatchDoc, FileProbe, IndexDoc, ProgressDoc, Settings

_FINGERPRINT_MAX = 64 << 20


def fingerprint(path: Path) -> str:
    """sha256 for files <= 64 MB, else "size=<n>:mtime=<ns>" (media files; their hashes live in stats)."""
    st = path.stat()
    return sha256_file(path) if st.st_size <= _FINGERPRINT_MAX else f"size={st.st_size}:mtime={st.st_mtime_ns}"


def _probe_from_index(job: JobPaths) -> Optional[FileProbe]:
    if not job.index.exists():
        return None
    ix = IndexDoc.model_validate_json(job.index.read_text())
    return FileProbe(path=str(job.root), ok=True, size=job.source().stat().st_size if job.source_dir.exists() else 0,
                     duration_s=ix.duration_s, fps=ix.fps[0] / ix.fps[1], n_frames=ix.n_frames, width=ix.width,
                     height=ix.height, rotation=ix.rotation)


class _ProgressWriter:
    """Wraps the stage progress callback: writes jobs/<id>/progress.json at most once per second."""

    def __init__(self, job: JobPaths, stage: str, echo: Optional[ProgressFn]):
        self.job, self.stage, self.echo, self.t0, self.t = job, stage, echo, time.monotonic(), 0.0

    def __call__(self, done: float, total: float, msg: str = "") -> None:
        if self.echo:
            self.echo(done, total, msg)
        now = time.monotonic()
        if now - self.t < 1.0 and done < total:
            return
        self.t = now
        frac = min(1.0, done / total) if total else 0.0
        el = now - self.t0
        rate = done / el if el > 0 else None
        eta_s = (total - done) / rate if rate else None
        atomic_write_json(self.job.progress, ProgressDoc(job_id=self.job.id, stage=self.stage, state="running",
                                                         done=done, total=total, fraction=frac, msg=msg, rate=rate,
                                                         eta_s=eta_s, updated=now_iso()), indent=None)


def run_stage(job: JobPaths, stage: str, actor: str = "cli", progress: Optional[ProgressFn] = None,
              cancel: Optional[CancelToken] = None, force: bool = False, **args) -> StageResult:
    """Run one stage synchronously with job.json bookkeeping, stage log, history and audit entries.
    Raises StageError if a dependency is not done; re-raises the stage's exception after recording it."""
    doc = load_job(job)
    missing = sorted(d for d in _all_deps(stage) if doc.stages[d].state not in SATISFIED)   # transitive
    if missing:
        raise StageError(f"{stage}: dependencies not done: {', '.join(missing)}", 2)
    settings: Settings = doc.settings
    log = stage_logger(job, stage)
    cancel = cancel or FileCancel(job.cancel_flag, threading.Event())
    t0 = time.monotonic()

    def start(d):
        s = d.stages[stage]
        s.state, s.started, s.finished, s.error, s.msg = "running", now_iso(), None, None, ""
        s.worker_pid, s.attempts, s.fraction = os.getpid(), s.attempts + 1, 0.0
        s.args = dict(args)
    update_job(job, start)
    log.info("start stage=%s actor=%s args=%s", stage, actor, sorted(args))
    try:
        fn = stage_function(stage)
        kw = dict(args)
        if force and stage in ("plan", "render"):
            kw["force"] = True
        res: StageResult = fn(job, settings, _ProgressWriter(job, stage, progress), cancel, **kw)
    except Cancelled:
        update_job(job, lambda d: _end(d, stage, "cancelled", t0, msg="cancelled"))
        log.info("cancelled")
        job.cancel_flag.unlink(missing_ok=True)
        raise
    except Exception as e:  # noqa: BLE001 - recorded, then re-raised
        update_job(job, lambda d: _end(d, stage, "failed", t0, error=f"{e.__class__.__name__}: {e}"))
        log.error("failed: %s", traceback.format_exc())
        audit_append(job, actor if actor in ("cli", "ui") else "worker", f"{stage}.failed", {"error": str(e)[:200]})
        raise
    outputs = {o: fingerprint(job.root / o) for o in res.outputs if (job.root / o).is_file()}

    def done(d):
        _end(d, stage, "done", t0, outputs=outputs, stats=res.stats)
        if stage == "ingest" and res.stats.get("sha256"):
            d.source.sha256 = res.stats["sha256"]
        for later in STAGES[STAGES.index(stage) + 1:]:     # downstream results are now out of date
            if d.stages[later].state == "done" and stage in _all_deps(later):
                d.stages[later].state = "stale"
    update_job(job, done)
    elapsed = time.monotonic() - t0
    log.info("done in %.1fs outputs=%s", elapsed, list(outputs))
    probe = _probe_from_index(job)
    if probe is not None:
        est = eta.stage_seconds(stage, probe, settings, eta.load_calibration(job.root.parent.parent))
        eta.record_history(job.root.parent.parent, job.id, stage, settings.preset,
                           probe.width * probe.height / 1e6 * probe.n_frames, est, elapsed)
    audit_append(job, actor if actor in ("cli", "ui") else "worker", f"{stage}.done", {"outputs": outputs})
    return res


def _all_deps(stage: str) -> set[str]:
    out: set[str] = set()
    for d in STAGE_DEPS[stage]:
        out |= {d} | _all_deps(d)
    return out


def _end(d, stage: str, state: str, t0: float, msg: str = "", error: Optional[str] = None,
         outputs: Optional[dict] = None, stats: Optional[dict] = None) -> None:
    s = d.stages[stage]
    s.state, s.finished, s.elapsed_s, s.worker_pid = state, now_iso(), round(time.monotonic() - t0, 2), None
    s.msg, s.error = msg, error
    if state == "done":
        s.fraction, s.outputs, s.stats = 1.0, outputs or {}, stats or {}


# ----------------------------------------------------------------------------------- WS-SERVER to implement
def create_batch(paths: list[str], settings: Settings, name: str = "", work: Optional[Path] = None,
                 start: bool = True) -> BatchDoc:
    """Create batches/<id>.json + one job per path, queue the overnight stages (CONTRACTS.md §3)."""
    raise NotImplementedError("WS-SERVER: create_batch")


def enqueue(job: JobPaths, stages: list[str], priority: int = 0, force: bool = False, args: dict | None = None
            ) -> None:
    """Mark stages "queued" (deps first) with priority; the worker picks them up."""
    raise NotImplementedError("WS-SERVER: enqueue")


def cancel_job(job: JobPaths) -> None:
    """Queued stages -> cancelled; running stage gets the CANCEL flag file."""
    raise NotImplementedError("WS-SERVER: cancel_job")


def retry(job: JobPaths, stage: Optional[str] = None) -> None:
    raise NotImplementedError("WS-SERVER: retry")


def recover(work: Path) -> list[str]:
    """On worker start: stages "running" whose worker_pid is dead -> "queued" (resume). Returns job ids."""
    raise NotImplementedError("WS-SERVER: recover")


def run_worker(work: Path, drain: bool = False, stop: Optional[threading.Event] = None) -> None:
    """Single worker loop: recover(), then repeatedly claim the highest-priority runnable queued stage (lock
    <work>/queue.lock), run_stage(actor="worker"), write <work>/worker.json heartbeat every 5 s.
    drain=True returns when nothing is runnable (CLI `run`)."""
    raise NotImplementedError("WS-SERVER: run_worker")
