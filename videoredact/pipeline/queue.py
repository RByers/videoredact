"""Persistent queue = the set of `queued` stages in all job.json files (CONTRACTS 3). Claiming, enqueue, cancel,
retry and recovery all run under <work>/queue.lock so the CLI, the server and the worker never double-run a stage.
Lock order: queue.lock, then the per-job .job.lock (update_job)."""
from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path
from typing import Optional

from ..common import eta, notify
from ..common.jobs import create_job, load_job
from ..common.jsonio import atomic_write_json, file_lock, read_model
from ..common.log import now_iso
from ..common.paths import JobPaths, batch_path, new_batch_id, work_root
from ..common.presets import stage_enabled
from ..common.progress import StageError
from ..contracts.models import (INTERACTIVE_STAGES, OVERNIGHT_STAGES, SATISFIED, STAGE_DEPS, STAGES, BatchDoc,
                                JobDoc, Settings)
from . import etasvc
from .runner import all_deps, downstream, upd

INTERACTIVE_PRIORITY = 10


class QueueError(StageError):
    """Expected queue refusal; `kind` maps to an API error code: busy | deps_not_done | stage_skipped | nothing."""

    def __init__(self, kind: str, msg: str):
        super().__init__(msg, 2)
        self.kind = kind


def _work(job: JobPaths) -> Path:
    return job.root.parent.parent


def _lock(work: Path):
    return file_lock(work / "queue.lock")


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="microseconds")


def pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def list_job_docs(work: Path) -> list[tuple[JobPaths, JobDoc]]:
    """All readable jobs (a half-written/corrupt job.json is skipped, never fatal)."""
    out = []
    jobs_dir = work / "jobs"
    if not jobs_dir.is_dir():
        return out
    for p in sorted(jobs_dir.iterdir()):
        if (p / "job.json").exists():
            jp = JobPaths(p)
            try:
                out.append((jp, load_job(jp)))
            except (OSError, ValueError):
                continue
    return out


def batch_order(work: Path) -> dict[str, int]:
    """job id -> position (batches oldest first, jobs in batch order)."""
    order: dict[str, int] = {}
    for bp in sorted((work / "batches").glob("*.json")):
        try:
            b = read_model(bp, BatchDoc)
        except (OSError, ValueError):
            continue
        for j in b.jobs:
            order.setdefault(j, len(order))
    return order


# ------------------------------------------------------------------------------------------------ enqueue
def _probe_est(job: JobPaths, doc: JobDoc) -> dict[str, float]:
    try:
        return etasvc.stage_estimates(_work(job), job, doc)
    except Exception:  # noqa: BLE001 - estimates are best effort
        return {}


def enqueue(job: JobPaths, stages: list[str], priority: int = 0, force: bool = False, args: dict | None = None
            ) -> list[str]:
    """Mark `stages` queued with `priority`, queueing unsatisfied dependencies first (deps already done/skipped
    are not re-run). An interactive stage whose *overnight* dependencies are not done raises
    QueueError("deps_not_done"); a running stage raises QueueError("busy"); a skipped one "stage_skipped".
    Downstream stages that were failed/cancelled go back to pending. Returns the stages newly queued, in order."""
    work = _work(job)
    unknown = [s for s in stages if s not in STAGES]
    if unknown:
        raise ValueError(f"unknown stage(s): {unknown}")
    with _lock(work):
        doc = load_job(job)
        order: list[str] = []
        requested = set(stages)
        interactive_only = all(s in INTERACTIVE_STAGES for s in stages)

        def visit(stage: str) -> None:
            if stage in order:
                return
            st = doc.stages[stage].state
            if stage in requested:
                if st == "running":
                    raise QueueError("busy", f"{stage} is running")
                if st == "skipped":
                    raise QueueError("stage_skipped", f"{stage} is skipped for this job (switched off in settings)")
            else:
                if st in SATISFIED or st == "queued":
                    return
                if st == "running":
                    raise QueueError("busy", f"{stage} is running")
                if interactive_only and stage in OVERNIGHT_STAGES:
                    raise QueueError("deps_not_done", f"dependency {stage} is {st}")
            if stage in requested and st == "queued":
                return
            for d in STAGE_DEPS[stage]:
                visit(d)
            order.append(stage)
        for s in STAGES:
            if s in requested:
                visit(s)
        if interactive_only:           # overnight deps still queued/running are "not done" too
            for s in stages:
                for d in all_deps(s):
                    if d in OVERNIGHT_STAGES and doc.stages[d].state in ("queued", "running"):
                        raise QueueError("deps_not_done", f"dependency {d} is {doc.stages[d].state}")
        est = _probe_est(job, doc)
        t = _now()

        def mark(d: JobDoc) -> None:
            for s in stages:                        # already queued: raise priority / refresh args only
                st = d.stages[s]
                if st.state == "queued":
                    st.priority = max(st.priority, priority)
                    if args:
                        st.args = {**st.args, **args}
            for s in order:
                st = d.stages[s]
                st.state, st.priority, st.queued_at = "queued", priority, t
                st.error, st.finished, st.msg, st.fraction, st.worker_pid = None, None, "", 0.0, None
                st.est_s = round(est.get(s, 0.0), 1) if est else None
                st.args = {}
                if s in requested:
                    st.args = dict(args or {})
                    if force and s in ("plan", "render"):
                        st.args["force"] = True
                for later in downstream(s):         # results of a re-queued stage invalidate failed/cancelled ones
                    if d.stages[later].state in ("failed", "cancelled"):
                        d.stages[later].state = "pending"
        upd(job, mark)
        if not any(s.state == "running" for s in load_job(job).stages.values()):
            job.cancel_flag.unlink(missing_ok=True)
    return order


def create_batch(paths: list[str], settings: Settings, name: str = "", work: Optional[Path] = None,
                 start: bool = True) -> BatchDoc:
    """Create batches/<id>.json + one job per path, queue the overnight stages (CONTRACTS.md §3). Nothing is
    copied until the ingest stage runs. All paths must exist before anything is created."""
    work = Path(work) if work else work_root()
    srcs = [Path(p) for p in paths]
    if not srcs:
        raise StageError("batch needs at least one file", 2)
    for p in srcs:
        if not p.is_file():
            raise FileNotFoundError(f"not a file: {p}")
    bid = new_batch_id()
    jobs = [create_job(p, settings, batch_id=bid, work=work) for p in srcs]
    est = None
    try:
        from ..common.video import quick_probe
        est = eta.estimate_cost([etasvc.cached_probe(str(p), p.stat().st_size, p.stat().st_mtime) or
                                 quick_probe(p) for p in srcs], settings,
                                calibration=eta.load_calibration(work), factors=eta.history_factors(work))
    except Exception:  # noqa: BLE001 - estimate is informational
        est = None
    doc = BatchDoc(id=bid, name=name or f"Batch {time.strftime('%Y-%m-%d %H:%M')}", created=now_iso(),
                   settings=settings, jobs=[j.id for j in jobs], state="running", estimate=est,
                   started=now_iso() if start else None)
    atomic_write_json(batch_path(bid, work), doc)
    if start:
        start_jobs(jobs)
    return doc


def start_jobs(jobs: list[JobPaths]) -> None:
    for j in jobs:
        d = load_job(j)
        enqueue(j, [s for s in OVERNIGHT_STAGES if stage_enabled(d.settings, s)], priority=0)


def start_batch(work: Path, bid: str) -> BatchDoc:
    """Queue the overnight stages of a batch created with start=False."""
    b = read_model(batch_path(bid, work), BatchDoc)
    if b.started is None:
        b.started = now_iso()
        atomic_write_json(batch_path(bid, work), b)
        start_jobs([JobPaths.for_id(j, work) for j in b.jobs if (work / "jobs" / j).exists()])
    return refresh_batch(work, bid)


def refresh_batch(work: Path, bid: str) -> BatchDoc:
    """Recompute the batch state from its jobs (running until every job's overnight stages are done / failed /
    cancelled) and persist if it changed."""
    p = batch_path(bid, work)
    b = read_model(p, BatchDoc)
    jobs = [load_job(JobPaths.for_id(j, work)) for j in b.jobs if (work / "jobs" / j / "job.json").exists()]
    active = any(s.state in ("queued", "running") for d in jobs for s in d.stages.values())
    new_state, new_fin = b.state, b.finished
    if b.state == "cancelled":
        if active:
            new_state, new_fin = "running", None
    elif b.started is None:
        new_state = "running"
    else:
        busy = any(d.status in ("queued", "processing") for d in jobs)
        new_state = "running" if busy else "done"
        new_fin = None if busy else (b.finished or now_iso())
    if (new_state, new_fin) != (b.state, b.finished):
        b.state, b.finished = new_state, new_fin
        atomic_write_json(p, b)
    return b


def cancel_batch(work: Path, bid: str) -> BatchDoc:
    p = batch_path(bid, work)
    b = read_model(p, BatchDoc)
    for j in b.jobs:
        jp = JobPaths.for_id(j, work)
        if (jp.root / "job.json").exists():
            cancel_job(jp)
    b = read_model(p, BatchDoc)
    b.state, b.finished = "cancelled", now_iso()
    atomic_write_json(p, b)
    return b


# ------------------------------------------------------------------------------------------------ cancel / retry
def cancel_job(job: JobPaths) -> None:
    """Queued stages -> cancelled; a running stage gets the CANCEL flag file (seen within ~1 s). A "running"
    stage whose worker process is dead is cancelled directly."""
    work = _work(job)
    with _lock(work):
        doc = load_job(job)
        flag = False

        def mark(d: JobDoc) -> None:
            nonlocal flag
            for s, st in d.stages.items():
                if st.state == "queued":
                    st.state, st.finished, st.msg, st.worker_pid = "cancelled", now_iso(), "cancelled", None
                elif st.state == "running":
                    if pid_alive(st.worker_pid):
                        flag = True
                    else:
                        st.state, st.finished, st.msg, st.worker_pid = "cancelled", now_iso(), "cancelled", None
        if any(s.state in ("queued", "running") for s in doc.stages.values()):
            upd(job, mark)
        if flag:
            job.cancel_flag.write_text(now_iso())
            notify.changed()


def retry(job: JobPaths, stage: Optional[str] = None) -> list[str]:
    """Failed/cancelled stage(s) and everything downstream -> queued. stage=None: every failed/cancelled stage.
    Unsatisfied failed/cancelled/stale upstream stages of a named stage are re-queued with it."""
    work = _work(job)
    with _lock(work):
        doc = load_job(job)
        if stage is not None and stage not in STAGES:
            raise ValueError(f"unknown stage {stage}")
        roots = [s for s in STAGES if doc.stages[s].state in ("failed", "cancelled")] if stage is None else [stage]
        if not roots:
            raise QueueError("nothing", "no failed or cancelled stage to retry")
        want: set[str] = set()
        for r in roots:
            want |= {r} | set(downstream(r))
            want |= {d for d in all_deps(r) if doc.stages[d].state in ("failed", "cancelled", "stale")}
        # never-run (pending) and already-queued downstream stages are left as they are
        want = {s for s in want if doc.stages[s].state in ("failed", "cancelled", "stale") or s in roots}
        want = {s for s in want if doc.stages[s].state not in ("skipped", "running")}
        order = [s for s in STAGES if s in want]
        if not order:
            raise QueueError("busy", "stage is running")
        t = _now()
        est = _probe_est(job, doc)

        def mark(d: JobDoc) -> None:
            for s in order:
                st = d.stages[s]
                st.state, st.queued_at, st.error, st.finished, st.msg = "queued", t, None, None, ""
                st.fraction, st.worker_pid, st.est_s = 0.0, None, round(est.get(s, 0.0), 1) if est else None
                st.priority = INTERACTIVE_PRIORITY if s in INTERACTIVE_STAGES else st.priority
        upd(job, mark)
        job.cancel_flag.unlink(missing_ok=True)
    return order


def recover(work: Path) -> list[str]:
    """On worker start: stages "running" whose worker_pid is dead -> "queued" (resume). A stale CANCEL flag turns
    them into "cancelled" instead. Returns the job ids touched."""
    touched: list[str] = []
    with _lock(work):
        for job, doc in list_job_docs(work):
            dead = [s for s, st in doc.stages.items() if st.state == "running" and not pid_alive(st.worker_pid)]
            if not dead:
                continue
            cancelled = job.cancel_flag.exists()

            def mark(d: JobDoc) -> None:
                for s in dead:
                    st = d.stages[s]
                    if cancelled:
                        st.state, st.finished, st.msg = "cancelled", now_iso(), "cancelled"
                    else:
                        st.state, st.queued_at, st.msg = "queued", _now(), "resumed after restart"
                    st.worker_pid = None
            upd(job, mark)
            if cancelled:
                job.cancel_flag.unlink(missing_ok=True)
            touched.append(job.id)
    return touched


# ------------------------------------------------------------------------------------------------ claim
def bench_running(work: Path) -> bool:
    """True while the server runs a calibration (the worker then leaves the queue alone)."""
    p = work / "bench.running"
    if not p.exists():
        return False
    try:
        pid = int(p.read_text().strip() or 0)
    except ValueError:
        pid = 0
    if pid_alive(pid):
        return True
    p.unlink(missing_ok=True)
    return False


def claim_next(work: Path, pid: Optional[int] = None) -> Optional[tuple[JobPaths, str]]:
    """Pick the runnable queued stage (all deps done/skipped) with highest priority, then oldest queued_at, then
    batch order, then pipeline order; mark it running for `pid` and return it."""
    pid = pid or os.getpid()
    if bench_running(work):
        return None
    with _lock(work):
        order = batch_order(work)
        best = None
        for job, doc in list_job_docs(work):
            for i, s in enumerate(STAGES):
                st = doc.stages[s]
                if st.state != "queued":
                    continue
                if any(doc.stages[d].state not in SATISFIED for d in STAGE_DEPS[s]):
                    continue
                key = (-st.priority, st.queued_at or "", order.get(job.id, 1 << 30), i, job.id)
                if best is None or key < best[0]:
                    best = (key, job, s)
        if best is None:
            return None
        _, job, stage = best

        def mark(d: JobDoc) -> None:
            st = d.stages[stage]
            st.state, st.worker_pid, st.started = "running", pid, now_iso()
        upd(job, mark)
        return job, stage
