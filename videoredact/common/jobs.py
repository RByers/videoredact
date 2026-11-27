"""job.json helpers shared by pipeline, server and CLI (CONTRACTS.md §3). All job.json writes go through
update_job() under the per-job lock, so server (cancel/enqueue) and worker (progress/state) never clobber each other."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Callable, Optional

from ..contracts.models import STAGES, JobDoc, Settings, SourceInfo, StageState, derive_status
from .jsonio import atomic_write_json, file_lock, read_model
from .log import now_iso
from .paths import JobPaths, new_job_id, work_root
from .presets import stage_enabled

# stage -> "module:function"; every function has the signature
#   fn(job: JobPaths, settings: Settings, progress: ProgressFn, cancel: CancelToken, **args) -> StageResult
STAGE_FUNCS = {
    "ingest": "videoredact.ingest:ingest",
    "motion": "videoredact.motion:compute_motion",
    "detect": "videoredact.detect:detect",
    "track": "videoredact.track:track",
    "plan": "videoredact.pipeline.stages:plan",          # track.draft_plan + objects-list thumbnails
    "render": "videoredact.render:render",
    "verify": "videoredact.verify:verify",
    "export": "videoredact.export:export",
}


def stage_function(stage: str) -> Callable:
    mod, fn = STAGE_FUNCS[stage].split(":")
    return getattr(importlib.import_module(mod), fn)


def _volume(p: Path) -> Optional[str]:
    parts = p.resolve().parts
    return "/".join(parts[:3])[1:] if len(parts) > 2 and parts[1] == "Volumes" else None


def create_job(src: str | Path, settings: Settings, batch_id: str | None = None, work: Path | None = None,
               job_id: str | None = None) -> JobPaths:
    """Create jobs/<id>/job.json for a source file (nothing is copied until the ingest stage)."""
    src = Path(src).resolve()
    st = src.stat()
    job = JobPaths.for_id(job_id or new_job_id(), work or work_root()).ensure()
    doc = JobDoc(id=job.id, batch_id=batch_id, created=now_iso(), label=src.name,
                 source=SourceInfo(path=str(src), name=src.name, size=st.st_size, mtime=st.st_mtime,
                                   volume=_volume(src)),
                 settings=settings,
                 stages={s: StageState(state="pending" if stage_enabled(settings, s) else "skipped") for s in STAGES})
    atomic_write_json(job.job_json, doc)
    return job


def load_job(job: JobPaths) -> JobDoc:
    return read_model(job.job_json, JobDoc)


def update_job(job: JobPaths, fn: Callable[[JobDoc], None], verify_pass: Optional[bool] = None) -> JobDoc:
    """Read-modify-write job.json under the job lock; recomputes status."""
    with file_lock(job.root / ".job.lock"):
        doc = load_job(job)
        fn(doc)
        doc.status = derive_status(doc.stages, verify_pass)
        atomic_write_json(job.job_json, doc)
        return doc


def list_jobs(work: Path | None = None) -> list[JobPaths]:
    w = work or work_root()
    return sorted((JobPaths(p) for p in (w / "jobs").iterdir() if (p / "job.json").exists()),
                  key=lambda j: os.path.getmtime(j.job_json))
