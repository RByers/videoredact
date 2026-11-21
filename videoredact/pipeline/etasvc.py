"""ETA service (ARCHITECTURE 15): stage estimates = common.eta.stage_seconds x history factor; live job ETA =
remaining queued/running stages. A running stage contributes (total - done) / rate from progress.json; the observed
speed of a running stage rescales the estimates of the same (stage, preset) queued elsewhere in the queue."""
from __future__ import annotations

import datetime as dt
import threading
from pathlib import Path
from typing import Optional

from ..common import eta
from ..common.jsonio import read_json
from ..common.paths import JobPaths
from ..common.video import quick_probe
from ..contracts.models import STAGES, FileProbe, JobDoc, ProgressDoc
from . import docs

_probe_cache: dict[tuple[str, int, float], FileProbe] = {}
_plock = threading.Lock()


def probe_for(job: JobPaths, doc: JobDoc) -> Optional[FileProbe]:
    """Facts for the ETA: from index.json once ingested, else quick_probe of the original file (cached)."""
    ix = docs.index_doc(job)
    if ix is not None:
        return FileProbe(path=doc.source.path, ok=True, size=doc.source.size, duration_s=ix.duration_s,
                         fps=ix.fps[0] / ix.fps[1] if ix.fps[1] else 0.0, n_frames=ix.n_frames, width=ix.width,
                         height=ix.height, rotation=ix.rotation, codec=ix.codec, has_audio=ix.audio.present)
    return cached_probe(doc.source.path, doc.source.size, doc.source.mtime)


def probe_file(path: str) -> FileProbe:
    """quick_probe with a (path, size, mtime) cache; failures are returned (ok=False), never raised."""
    try:
        st = Path(path).stat()
    except OSError:
        return FileProbe(path=path, ok=False, error="file not found")
    key = (path, st.st_size, st.st_mtime)
    with _plock:
        hit = _probe_cache.get(key)
    if hit is not None:
        return hit
    try:
        p = quick_probe(path)
    except Exception as e:  # noqa: BLE001 - ETA/probe must never break the API
        p = FileProbe(path=path, ok=False, error=f"probe failed: {e.__class__.__name__}")
    with _plock:
        if len(_probe_cache) > 500:
            _probe_cache.clear()
        _probe_cache[key] = p
    return p


def cached_probe(path: str, size: int = 0, mtime: float = 0.0) -> Optional[FileProbe]:
    p = probe_file(path)
    return p if p.ok else None


def stage_estimates(work: Path, job: JobPaths, doc: JobDoc, cal=None, factors=None) -> dict[str, float]:
    """Seconds per not-yet-done, enabled stage of the job (0 for skipped, absent for done)."""
    cal = cal or eta.load_calibration(work)
    factors = factors if factors is not None else eta.history_factors(work)
    p = probe_for(job, doc)
    out: dict[str, float] = {}
    for s in STAGES:
        st = doc.stages[s].state
        if st == "done":
            continue
        if st == "skipped" or p is None:
            out[s] = 0.0
            continue
        out[s] = eta.stage_seconds(s, p, doc.settings, cal) * factors.get((s, doc.settings.preset), 1.0)
    return out


def _read_progress(job: JobPaths) -> Optional[ProgressDoc]:
    try:
        return ProgressDoc.model_validate(read_json(job.progress))
    except (OSError, ValueError):
        return None


def queue_eta(work: Path, jobs: list[tuple[JobPaths, JobDoc]]) -> dict[str, float]:
    """{job_id: remaining seconds} for every job that has queued or running stages."""
    cal = eta.load_calibration(work)
    factors = eta.history_factors(work)
    ests = {j.id: stage_estimates(work, j, d, cal, factors) for j, d in jobs}
    # observed/estimated ratio per (stage, preset) from stages that are running right now
    ratios: dict[tuple[str, str], float] = {}
    live: dict[tuple[str, str], float] = {}          # (job, stage) -> remaining seconds
    for j, d in jobs:
        for s, st in d.stages.items():
            if st.state != "running":
                continue
            est = ests[j.id].get(s, 0.0)
            pg = _read_progress(j)
            if pg and pg.stage == s and pg.total > 0 and pg.rate and pg.done > 0:
                live[(j.id, s)] = max(0.0, (pg.total - pg.done) / pg.rate)
                if est > 0:
                    ratios[(s, d.settings.preset)] = min(4.0, max(0.25, (pg.total / pg.rate) / est))
            else:
                live[(j.id, s)] = est * (1.0 - min(1.0, st.fraction))
    out: dict[str, float] = {}
    for j, d in jobs:
        tot, any_work = 0.0, False
        for s, st in d.stages.items():
            if st.state == "running":
                tot += live.get((j.id, s), 0.0)
                any_work = True
            elif st.state == "queued":
                tot += ests[j.id].get(s, 0.0) * ratios.get((s, d.settings.preset), 1.0)
                any_work = True
        if any_work:
            out[j.id] = round(tot, 1)
    return out


def finish_at(eta_s: Optional[float], now: Optional[dt.datetime] = None) -> Optional[str]:
    if eta_s is None:
        return None
    now = now or dt.datetime.now().astimezone()
    return (now + dt.timedelta(seconds=eta_s)).isoformat(timespec="seconds")
