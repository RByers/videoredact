"""run_stage: the ONE way a stage is executed (CLI, worker, tests). Does the job.json bookkeeping, stage log,
progress.json, history and audit entries. Stage functions come from pipeline.registry (injectable)."""
from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

from ..common import eta
from ..common.jobs import load_job, update_job
from ..common.jsonio import atomic_write_json, sha256_file
from ..common.log import audit_append, now_iso, stage_logger
from ..common.paths import JobPaths
from ..common.progress import Cancelled, CancelToken, FileCancel, ProgressFn, StageError, StageResult
from ..contracts.models import SATISFIED, STAGE_DEPS, STAGES, FileProbe, IndexDoc, JobDoc, ProgressDoc, Settings
from . import docs, registry

_FINGERPRINT_MAX = 64 << 20


def fingerprint(path: Path) -> str:
    """sha256 for files <= 64 MB, else "size=<n>:mtime=<ns>" (media files; their hashes live in stats)."""
    st = path.stat()
    return sha256_file(path) if st.st_size <= _FINGERPRINT_MAX else f"size={st.st_size}:mtime={st.st_mtime_ns}"


def all_deps(stage: str) -> set[str]:
    out: set[str] = set()
    for d in STAGE_DEPS[stage]:
        out |= {d} | all_deps(d)
    return out


def downstream(stage: str) -> list[str]:
    """Stages that (transitively) depend on `stage`, in pipeline order."""
    return [s for s in STAGES if stage in all_deps(s)]


def upd(job: JobPaths, fn: Callable[[JobDoc], None]) -> JobDoc:
    """update_job with the verify-pass flag read from disk, so status "verified" is derived correctly."""
    return update_job(job, fn, verify_pass=docs.verify_pass(job))


def _probe_from_index(job: JobPaths) -> Optional[FileProbe]:
    ix: Optional[IndexDoc] = docs.index_doc(job)
    if ix is None:
        return None
    try:
        size = job.source().stat().st_size
    except FileNotFoundError:
        size = 0
    return FileProbe(path=str(job.root), ok=True, size=size, duration_s=ix.duration_s, fps=ix.fps[0] / ix.fps[1],
                     n_frames=ix.n_frames, width=ix.width, height=ix.height, rotation=ix.rotation)


class _ProgressWriter:
    """Stage progress callback: writes jobs/<id>/progress.json at most once per second and copies fraction/msg
    into job.json every 5 s (so the queue view survives a restart)."""
    MIN_INTERVAL_S = 1.0

    def __init__(self, job: JobPaths, stage: str, echo: Optional[ProgressFn]):
        self.job, self.stage, self.echo = job, stage, echo
        self.t0, self.t, self.tj = time.monotonic(), 0.0, time.monotonic()

    def __call__(self, done: float, total: float, msg: str = "") -> None:
        if self.echo:
            self.echo(done, total, msg)
        now = time.monotonic()
        if now - self.t < self.MIN_INTERVAL_S and done < total:
            return
        self.t = now
        self.write("running", done, total, msg)
        if now - self.tj >= 5.0:
            self.tj = now
            frac = min(1.0, done / total) if total else 0.0

            def f(d: JobDoc) -> None:
                s = d.stages[self.stage]
                s.fraction, s.msg = frac, msg[:200]
            try:
                upd(self.job, f)
            except Exception:  # noqa: BLE001 - progress bookkeeping must never kill a stage
                pass

    def write(self, state: str, done: float, total: float, msg: str = "") -> None:
        frac = min(1.0, done / total) if total else (1.0 if state == "done" else 0.0)
        el = time.monotonic() - self.t0
        rate = done / el if el > 0 and done > 0 else None
        eta_s = (total - done) / rate if rate and state == "running" else None
        atomic_write_json(self.job.progress, ProgressDoc(job_id=self.job.id, stage=self.stage, state=state,
                                                         done=done, total=total, fraction=frac, msg=msg, rate=rate,
                                                         eta_s=eta_s, updated=now_iso()), indent=None)


def run_stage(job: JobPaths, stage: str, actor: str = "cli", progress: Optional[ProgressFn] = None,
              cancel: Optional[CancelToken] = None, force: bool = False, **args) -> StageResult:
    """Run one stage synchronously with job.json bookkeeping, stage log, progress.json, history and audit entries.
    Raises StageError if a dependency is not done; re-raises the stage's exception after recording it. If the
    cancel token is a FileCancel whose event (worker shutdown) is set but no CANCEL flag exists, the stage goes
    back to `queued` (resume after restart) instead of `cancelled`."""
    doc = load_job(job)
    missing = sorted(d for d in all_deps(stage) if doc.stages[d].state not in SATISFIED)   # transitive
    if missing:
        raise StageError(f"{stage}: dependencies not done: {', '.join(missing)}", 2)
    settings: Settings = doc.settings
    log = stage_logger(job, stage)
    cancel = cancel or FileCancel(job.cancel_flag, threading.Event())
    t0 = time.monotonic()
    pw = _ProgressWriter(job, stage, progress)
    audit_actor = actor if actor in ("cli", "ui") else "worker"

    def start(d: JobDoc) -> None:
        s = d.stages[stage]
        s.state, s.started, s.finished, s.error, s.msg = "running", now_iso(), None, None, ""
        s.worker_pid, s.attempts, s.fraction = os.getpid(), s.attempts + 1, 0.0
        s.args = dict(args)
    upd(job, start)
    pw.write("running", 0, 0, "starting")
    log.info("start stage=%s actor=%s args=%s", stage, actor, sorted(args))
    try:
        fn = registry.get(stage)
        kw = dict(args)
        if force and stage in ("plan", "render"):
            kw["force"] = True
        res: StageResult = fn(job, settings, pw, cancel, **kw)
        if res is None:
            res = StageResult()
    except Cancelled:
        interrupted = (isinstance(cancel, FileCancel) and cancel.event is not None and cancel.event.is_set()
                       and not job.cancel_flag.exists())
        if interrupted:
            upd(job, lambda d: _end(d, stage, "queued", t0, msg="interrupted, will resume"))
            log.info("interrupted by worker shutdown; re-queued")
        else:
            upd(job, lambda d: _end(d, stage, "cancelled", t0, msg="cancelled"))
            log.info("cancelled")
            job.cancel_flag.unlink(missing_ok=True)
            pw.write("cancelled", 0, 0, "cancelled")
        raise
    except Exception as e:  # noqa: BLE001 - recorded, then re-raised
        err = f"{e.__class__.__name__}: {e}"
        upd(job, lambda d: _end(d, stage, "failed", t0, error=err))
        log.error("failed: %s", traceback.format_exc())
        pw.write("failed", 0, 0, err[:200])
        audit_append(job, audit_actor, f"{stage}.failed", {"error": str(e)[:200]})
        raise
    outputs = {o: fingerprint(job.root / o) for o in res.outputs if (job.root / o).is_file()}

    def done(d: JobDoc) -> None:
        _end(d, stage, "done", t0, outputs=outputs, stats=res.stats)
        if stage == "ingest" and res.stats.get("sha256"):
            d.source.sha256 = res.stats["sha256"]
        for later in STAGES[STAGES.index(stage) + 1:]:     # downstream results are now out of date
            if d.stages[later].state == "done" and stage in all_deps(later):
                d.stages[later].state = "stale"
    upd(job, done)
    elapsed = time.monotonic() - t0
    pw.write("done", 1, 1, "done")
    log.info("done in %.1fs outputs=%s", elapsed, list(outputs))
    if stage == "plan" and job.plan_ops.exists():       # a fresh draft plan starts a new edit history
        job.plan_ops.replace(job.root / f"plan.ops.{time.strftime('%Y%m%d%H%M%S')}.jsonl")
    probe = _probe_from_index(job)
    if probe is not None:
        work = job.root.parent.parent
        est = eta.stage_seconds(stage, probe, settings, eta.load_calibration(work))
        eta.record_history(work, job.id, stage, settings.preset,
                           probe.width * probe.height / 1e6 * probe.n_frames, est, elapsed)
    audit_append(job, audit_actor, f"{stage}.done", {"outputs": outputs})
    return res


def _end(d: JobDoc, stage: str, state: str, t0: float, msg: str = "", error: Optional[str] = None,
         outputs: Optional[dict] = None, stats: Optional[dict] = None) -> None:
    s = d.stages[stage]
    s.state, s.finished, s.elapsed_s, s.worker_pid = state, now_iso(), round(time.monotonic() - t0, 2), None
    s.msg, s.error = msg, error
    if state == "queued":
        s.finished = None
    if state == "done":
        s.fraction, s.outputs, s.stats = 1.0, outputs or {}, stats or {}
