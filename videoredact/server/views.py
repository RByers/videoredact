"""JobSummary / BatchSummary / progress assembly (read-only views over the job directories)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from ..common.jsonio import read_json, read_model
from ..common.jobs import load_job
from ..common.paths import JobPaths
from ..contracts.api import BatchSummary, JobSummary
from ..contracts.models import BatchDoc, JobDoc, ProgressDoc
from ..pipeline import docs, etasvc, queue, refresh_batch, worker_status


def build_summary(job: JobPaths, doc: JobDoc, etas: dict[str, float]) -> JobSummary:
    ix = docs.index_doc(job)
    plan = docs.plan_doc(job)
    rep, cur = docs.verify_report(job)
    eta_s = etas.get(job.id)
    return JobSummary(id=doc.id, batch_id=doc.batch_id, label=doc.label, status=doc.status, stages=doc.stages,
                      duration_s=ix.duration_s if ix else None, n_frames=ix.n_frames if ix else None,
                      eta_s=eta_s, finish_at=etasvc.finish_at(eta_s), plan_rev=plan.rev if plan else None,
                      verify_status=(rep.status if cur else "stale") if rep else None)


def all_etas(work: Path, docs_: Optional[list] = None) -> dict[str, float]:
    return etasvc.queue_eta(work, docs_ if docs_ is not None else queue.list_job_docs(work))


def job_summary(work: Path, job: JobPaths, etas: Optional[dict[str, float]] = None) -> JobSummary:
    return build_summary(job, load_job(job), etas if etas is not None else all_etas(work))


def list_batches(work: Path) -> list[BatchDoc]:
    out = []
    for p in (work / "batches").glob("*.json"):
        try:
            out.append(read_model(p, BatchDoc))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda b: (b.created, b.id), reverse=True)


def batch_summary(work: Path, b: BatchDoc, etas: dict[str, float], by_id: dict[str, tuple[JobPaths, JobDoc]]
                  ) -> BatchSummary:
    try:
        b = refresh_batch(work, b.id)
    except (OSError, ValueError):
        pass
    jobs = [build_summary(*by_id[j], etas) for j in b.jobs if j in by_id]
    eta_s = round(sum(j.eta_s for j in jobs if j.eta_s is not None), 1) if any(j.eta_s is not None for j in jobs) \
        else None
    return BatchSummary(id=b.id, name=b.name, created=b.created, state=b.state, settings=b.settings, jobs=jobs,
                        estimate=b.estimate, eta_s=eta_s, finish_at=etasvc.finish_at(eta_s))


def snapshot(work: Path):
    """(job docs by id, etas) in one pass."""
    jd = queue.list_job_docs(work)
    return {j.id: (j, d) for j, d in jd}, etasvc.queue_eta(work, jd)


def progress_docs(work: Path, by_id: dict, etas: dict[str, float]) -> list[ProgressDoc]:
    """ProgressDoc (+ job_eta_s) for every job that has a running stage."""
    out = []
    for jid, (job, doc) in by_id.items():
        running = [s for s, st in doc.stages.items() if st.state == "running"]
        if not running:
            continue
        try:
            pg = ProgressDoc.model_validate(read_json(job.progress))
        except (OSError, ValueError):
            continue
        if pg.stage in running:
            pg.job_eta_s = etas.get(jid)
            out.append(pg)
    return out


def worker_doc(work: Path) -> dict:
    return worker_status(work)


__all__ = ["build_summary", "job_summary", "list_batches", "batch_summary", "snapshot", "progress_docs",
           "worker_doc", "all_etas"]
