"""Health, licences, presets, hygiene, volume/file discovery, probe, ETA estimate, calibration."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import threading
from pathlib import Path
from typing import Optional

import mimetypes

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, JSONResponse

from .. import __version__
from ..common import eta, licenses, notify, presets
from ..common.progress import Cancelled
from ..common.video import VIDEO_EXTS
from ..contracts import dump
from ..contracts.api import EstimateRequest, FileEntry, ProbeRequest, Volume
from ..contracts.models import OVERNIGHT_STAGES
from ..pipeline import etasvc, queue, registry, worker_status
from .core import ApiError, Ctx, get_ctx

router = APIRouter()
MAX_FILES = 5000
SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", "lost+found", "node_modules"}


@router.get("/api/health")
def health(ctx: Ctx = Depends(get_ctx)):
    return {"ok": True, "version": __version__, "noncommercial": True, "worker": worker_status(ctx.work)}


@router.get("/api/licenses")
def get_licenses():
    return licenses.load()


@router.get("/api/presets")
def get_presets():
    return presets.presets_public()


@router.get("/api/hygiene")
def hygiene(ctx: Ctx = Depends(get_ctx)):
    return registry.get("hygiene_audit")(ctx.work)


# ------------------------------------------------------------------------------------------------ discovery
def _volume(p: Path) -> Optional[Volume]:
    try:
        du = shutil.disk_usage(p)
    except OSError:
        return None
    return Volume(path=str(p), name=p.name, total_bytes=du.total, free_bytes=du.free, writable=os.access(p, os.W_OK))


@router.get("/api/volumes")
def volumes(ctx: Ctx = Depends(get_ctx)):
    out: list[Volume] = []
    try:
        entries = sorted(os.scandir(ctx.volumes_root), key=lambda e: e.name.lower())
    except OSError:
        entries = []
    for e in entries:
        if e.name.startswith(".") or e.is_symlink() or not e.is_dir():
            continue                     # the boot volume is a symlink to / on macOS: never offered
        v = _volume(Path(e.path))
        if v:
            v.removable = True           # anything mounted under /Volumes (the boot disk symlink is skipped)
            out.append(v)
    if ctx.samples_dir:
        sv = _volume(ctx.samples_dir)
        if sv:
            sv.name = "Sample videos"
            sv.removable = False
            sv.writable = False          # a source only; never offered as an export destination
            out.append(sv)
    if ctx.exports_dir:
        ev = _volume(ctx.exports_dir)
        if ev:
            ev.name = "Local exports (test)"
            ev.removable = False
            out.append(ev)
    w = _volume(ctx.work)
    if w:
        w.name = "Work disk"
        w.removable = False
        out.append(w)
    return [dump(v) for v in out]


@router.get("/api/files")
def files(root: str, depth: int = Query(3, ge=1, le=8), ctx: Ctx = Depends(get_ctx)):
    base = ctx.safe_path(root, must_exist=True)
    if not base.is_dir():
        raise ApiError(400, "not_a_directory", root)
    out: list[FileEntry] = []

    def walk(d: Path, level: int) -> None:
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            return
        for e in entries:
            if len(out) >= MAX_FILES:
                return
            if e.name.startswith(".") or e.is_symlink():      # hidden, AppleDouble "._*", links (never followed)
                continue
            if e.is_dir():
                if level < depth and e.name not in SKIP_DIRS:
                    walk(Path(e.path), level + 1)
            elif e.is_file() and Path(e.name).suffix.lower() in VIDEO_EXTS:
                try:
                    st = e.stat()
                except OSError:
                    continue
                out.append(FileEntry(path=e.path, rel=os.path.relpath(e.path, base), size=st.st_size,
                                     mtime=st.st_mtime, video=Path(e.name).suffix.lower() in VIDEO_EXTS))
    walk(base, 1)
    return [dump(f) for f in out]


@router.get("/api/source")
def source(path: str, ctx: Ctx = Depends(get_ctx)):
    """Stream a source video (Range-capable) so the batch setup screen can preview a file before it is a job.
    Read-only, video extensions only, same allowed roots as /api/files."""
    real = ctx.safe_path(path, must_exist=True)
    if not real.is_file() or real.suffix.lower() not in VIDEO_EXTS:
        raise ApiError(400, "not_a_video", path)
    mt = {".mov": "video/quicktime", ".mkv": "video/x-matroska", ".mts": "video/mp2t", ".m2ts": "video/mp2t",
          ".ts": "video/mp2t"}.get(real.suffix.lower()) or mimetypes.guess_type(real.name)[0] or "application/octet-stream"
    return FileResponse(real, media_type=mt)       # Range / 206 / 416 handled by Starlette


@router.post("/api/probe")
def probe(req: ProbeRequest, ctx: Ctx = Depends(get_ctx)):
    if not req.paths or len(req.paths) > 500:
        raise ApiError(422, "bad_request", "1..500 paths")
    paths = [str(ctx.safe_path(p)) for p in req.paths]
    return [dump(etasvc.probe_file(p)) for p in paths]


@router.post("/api/estimate")
def estimate(req: EstimateRequest, ctx: Ctx = Depends(get_ctx)):
    if not req.paths:
        raise ApiError(422, "bad_request", "no files")
    paths = [str(ctx.safe_path(p)) for p in req.paths]
    now = dt.datetime.now().astimezone()
    if req.start_at:
        try:
            start = dt.datetime.fromisoformat(req.start_at)
            if start.tzinfo is None:
                start = start.astimezone()
        except ValueError:
            raise ApiError(422, "bad_request", "start_at must be ISO 8601")
    else:
        ahead = sum(queue_ahead(ctx).values())
        start = now + dt.timedelta(seconds=ahead)
    probes = [etasvc.probe_file(p) for p in paths]
    est = eta.estimate_cost(probes, req.settings, OVERNIGHT_STAGES, start_at=start,
                            calibration=eta.load_calibration(ctx.work), factors=eta.history_factors(ctx.work))
    return dump(est)


def queue_ahead(ctx: Ctx) -> dict[str, float]:
    """Remaining seconds of everything already queued/running (a new batch starts after it)."""
    return etasvc.queue_eta(ctx.work, queue.list_job_docs(ctx.work))


# ------------------------------------------------------------------------------------------------ calibration
@router.get("/api/calibration")
def get_calibration(ctx: Ctx = Depends(get_ctx)):
    return dump(eta.load_calibration(ctx.work))


@router.post("/api/calibration/run", status_code=202)
def run_calibration(ctx: Ctx = Depends(get_ctx)):
    w = worker_status(ctx.work)
    if (w["alive"] and w["current"]) or ctx.bench_state.get("running"):
        raise ApiError(409, "worker_busy", "the worker is running a stage")
    if any(st.state == "running" for _, d in queue.list_job_docs(ctx.work) for st in d.stages.values()):
        raise ApiError(409, "worker_busy", "a stage is running")
    st = ctx.bench_state
    st.update(running=True, fraction=0.0, msg="starting", done=False, error=None)
    marker = ctx.work / "bench.running"
    marker.write_text(str(os.getpid()))
    stop = threading.Event()

    def progress(done: float, total: float, msg: str = "") -> None:
        st.update(fraction=min(1.0, done / total) if total else 0.0, msg=msg)
        notify.changed()                    # bench_state is in memory: tell SSE streams

    def runner() -> None:
        try:
            registry.get("calibrate")(ctx.work, None, progress, stop)
            st.update(fraction=1.0, msg="done", error=None)
        except Cancelled:
            st.update(msg="cancelled", error="cancelled")
        except NotImplementedError as e:
            st.update(msg="not implemented", error=f"not implemented: {e}")
        except Exception as e:  # noqa: BLE001 - reported over SSE
            st.update(msg="failed", error=f"{e.__class__.__name__}: {e}")
        finally:
            st.update(running=False, done=True)
            marker.unlink(missing_ok=True)
            notify.changed()
    ctx.bench_thread = threading.Thread(target=runner, daemon=True, name="vr-bench")
    ctx.bench_thread.start()
    return JSONResponse({"started": True}, status_code=202)
