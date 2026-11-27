"""Batches, job lifecycle (run / cancel / retry / purge), logs, audit, SSE and polling progress."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ..common import notify
from ..common.jobs import load_job
from ..common.jsonio import atomic_write_json, file_lock, read_json, read_model
from ..common.log import audit_check
from ..common.paths import JobPaths, batch_path
from ..common.video import VIDEO_EXTS
from ..contracts import dump
from ..contracts.api import CreateBatchRequest, RetryRequest, RunStagesRequest
from ..contracts.models import STAGES, BatchDoc, ProgressDoc
from .. import pipeline
from ..pipeline import QueueError, queue, worker_status
from . import views
from .core import BID_RE, ApiError, Ctx, get_ctx

router = APIRouter()

_QUEUE_KIND = {"busy": 409, "deps_not_done": 409, "stage_skipped": 409, "nothing": 409}


def queue_error(e: QueueError) -> ApiError:
    return ApiError(_QUEUE_KIND.get(e.kind, 409), e.kind, str(e))


def get_batch(ctx: Ctx, bid: str) -> BatchDoc:
    if not BID_RE.match(bid) or not batch_path(bid, ctx.work).exists():
        raise ApiError(404, "no_such_batch", bid)
    return read_model(batch_path(bid, ctx.work), BatchDoc)


def summary_of(ctx: Ctx, jid: str):
    job = ctx.job(jid)
    return dump(views.job_summary(ctx.work, job))


# ------------------------------------------------------------------------------------------------ batches
@router.post("/api/batches", status_code=201)
def create_batch(req: CreateBatchRequest, ctx: Ctx = Depends(get_ctx)):
    if not req.paths:
        raise ApiError(422, "bad_request", "no files")
    if len(set(req.paths)) != len(req.paths):
        raise ApiError(422, "bad_request", "duplicate paths")
    paths = []
    for p in req.paths:
        real = ctx.safe_path(p, must_exist=True)
        if not real.is_file():
            raise ApiError(422, "not_a_file", Path(p).name)
        if real.suffix.lower() not in VIDEO_EXTS:
            raise ApiError(422, "not_a_video", f"unsupported extension {real.suffix}")
        paths.append(str(real))
    try:
        b = pipeline.create_batch(paths, req.settings, name=req.name, work=ctx.work, start=req.start)
    except FileNotFoundError as e:
        raise ApiError(404, "not_found", str(e))
    return JSONResponse(dump(_batch_summary(ctx, b.id)), status_code=201)


def _batch_summary(ctx: Ctx, bid: str):
    b = get_batch(ctx, bid)
    by_id, etas = views.snapshot(ctx.work)
    return views.batch_summary(ctx.work, b, etas, by_id)


@router.get("/api/batches")
def list_batches(ctx: Ctx = Depends(get_ctx)):
    by_id, etas = views.snapshot(ctx.work)
    return [dump(views.batch_summary(ctx.work, b, etas, by_id)) for b in views.list_batches(ctx.work)]


@router.get("/api/batches/{bid}")
def get_batch_summary(bid: str, ctx: Ctx = Depends(get_ctx)):
    return dump(_batch_summary(ctx, bid))


@router.post("/api/batches/{bid}/start")
def start_batch(bid: str, ctx: Ctx = Depends(get_ctx)):
    """Additive: queue a batch that was created with start=false."""
    get_batch(ctx, bid)
    queue.start_batch(ctx.work, bid)
    return dump(_batch_summary(ctx, bid))


@router.post("/api/batches/{bid}/cancel")
def cancel_batch(bid: str, ctx: Ctx = Depends(get_ctx)):
    get_batch(ctx, bid)
    queue.cancel_batch(ctx.work, bid)
    return dump(_batch_summary(ctx, bid))


# ------------------------------------------------------------------------------------------------ jobs
@router.get("/api/jobs")
def list_jobs(batch: Optional[str] = None, status: Optional[str] = None, ctx: Ctx = Depends(get_ctx)):
    by_id, etas = views.snapshot(ctx.work)
    order: dict[str, int] = {}
    for bi, b in enumerate(views.list_batches(ctx.work)):          # newest batch first, jobs in batch order
        for ji, j in enumerate(b.jobs):
            order.setdefault(j, bi * 10000 + ji)
    out = []
    for jid, (job, doc) in sorted(by_id.items(), key=lambda kv: (order.get(kv[0], 1 << 40), kv[0])):
        if batch and doc.batch_id != batch:
            continue
        if status and doc.status != status:
            continue
        out.append(dump(views.build_summary(job, doc, etas)))
    return out


@router.get("/api/jobs/{jid}")
def job_detail(jid: str, ctx: Ctx = Depends(get_ctx)):
    from ..pipeline import docs
    job = ctx.job(jid)
    by_id, etas = views.snapshot(ctx.work)
    doc = load_job(job)
    pgs = {p.job_id: p for p in views.progress_docs(ctx.work, by_id, etas)}
    ix = docs.index_doc(job)
    progress = pgs.get(jid)
    if progress is None:                       # last written progress.json of a finished stage (state done/failed)
        try:
            progress = ProgressDoc.model_validate(read_json(job.progress))
        except (OSError, ValueError):
            progress = None
    return {"job": dump(doc), "summary": dump(views.build_summary(job, doc, etas)),
            "index": dump(ix) if ix else None, "progress": dump(progress) if progress else None}


@router.post("/api/jobs/{jid}/run")
def run_stages(jid: str, req: RunStagesRequest, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    if not req.stages or any(s not in STAGES for s in req.stages):
        raise ApiError(422, "bad_stage", f"stages must be a non-empty subset of {list(STAGES)}")
    args = dict(req.args)
    if "export" in req.stages:
        args = _export_args(ctx, job, args)
    try:
        queue.enqueue(job, list(req.stages), priority=queue.INTERACTIVE_PRIORITY, force=req.force, args=args)
    except QueueError as e:
        raise queue_error(e)
    return summary_of(ctx, jid)


def _export_args(ctx: Ctx, job: JobPaths, args: dict) -> dict:
    from .routes_review import export_args
    return export_args(ctx, job, args)


@router.post("/api/jobs/{jid}/cancel")
def cancel(jid: str, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    queue.cancel_job(job)
    return summary_of(ctx, jid)


@router.post("/api/jobs/{jid}/retry")
def retry(jid: str, req: Optional[RetryRequest] = None, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    try:
        queue.retry(job, req.stage if req else None)
    except QueueError as e:
        raise queue_error(e)
    except ValueError as e:
        raise ApiError(422, "bad_stage", str(e))
    return summary_of(ctx, jid)


def _busy_stages(job: JobPaths) -> list[str]:
    if not job.job_json.exists():
        return []
    return [s for s, st in load_job(job).stages.items() if st.state in ("running", "queued")]


def _purge_job_files(job: JobPaths) -> None:
    """Remove a job's whole working directory. Caller holds W/queue.lock and has checked nothing is busy."""
    try:
        from ..render import forget_preview
        from . import thumbs
        thumbs.forget(job)           # stop the thumbnail sweep first: it would reopen the source
        forget_preview(job)          # close cached decoders / preview state before the files go away
    except Exception:  # noqa: BLE001 - purge must not fail on cache cleanup
        pass
    shutil.rmtree(job.root)


@router.delete("/api/jobs/{jid}", status_code=204)
def purge(jid: str, confirm: str = "", ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    if confirm != jid:
        raise ApiError(400, "confirm_required", "pass ?confirm=<job id>")
    with file_lock(ctx.work / "queue.lock"):
        busy = _busy_stages(job)
        if busy:
            raise ApiError(409, "job_busy", f"stages {busy} are queued or running; cancel the job first")
        bid = load_job(job).batch_id
        _purge_job_files(job)
    if bid and batch_path(bid, ctx.work).exists():
        with file_lock(ctx.work / "batches" / f"{bid}.lock"):
            b = read_model(batch_path(bid, ctx.work), BatchDoc)
            b.jobs = [j for j in b.jobs if j != jid]
            atomic_write_json(batch_path(bid, ctx.work), b)
    notify.changed()
    return Response(status_code=204)


@router.delete("/api/batches/{bid}", status_code=204)
def delete_batch(bid: str, confirm: str = "", ctx: Ctx = Depends(get_ctx)):
    """Delete a batch and every working file of its jobs (source copies, proxies, detections, plans, renders,
    logs, ...). All or nothing: refused while any of its jobs has a queued or running stage. Exported copies on
    the stick are not touched."""
    b = get_batch(ctx, bid)
    if confirm != bid:
        raise ApiError(400, "confirm_required", "pass ?confirm=<batch id>")
    with file_lock(ctx.work / "queue.lock"):
        b = get_batch(ctx, bid)
        jobs = [JobPaths.for_id(j, ctx.work) for j in b.jobs]
        jobs = [j for j in jobs if j.root.is_dir()]
        busy = {j.id: s for j in jobs if (s := _busy_stages(j))}
        if busy:
            raise ApiError(409, "batch_busy", f"jobs {sorted(busy)} have queued or running stages; cancel the batch first")
        with file_lock(ctx.work / "batches" / f"{bid}.lock"):
            for j in jobs:
                _purge_job_files(j)
            batch_path(bid, ctx.work).unlink(missing_ok=True)
        (ctx.work / "batches" / f"{bid}.lock").unlink(missing_ok=True)
    notify.changed()
    return Response(status_code=204)


@router.get("/api/jobs/{jid}/log/{stage}")
def stage_log(jid: str, stage: str, tail: int = Query(200, ge=1, le=20000), ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    if stage not in STAGES:
        raise ApiError(404, "no_such_stage", stage)
    p = job.log(stage)
    if not p.exists():
        return PlainTextResponse("")
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 2_000_000))
        data = f.read().decode("utf-8", "replace")
    return PlainTextResponse("\n".join(data.splitlines()[-tail:]) + "\n")


@router.get("/api/jobs/{jid}/audit")
def audit(jid: str, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    if not job.audit.exists():
        return {"ok": True, "bad_seq": None, "entries": []}
    ok, bad = audit_check(job.audit)
    entries = [json.loads(line) for line in job.audit.read_text().splitlines() if line.strip()]
    return {"ok": ok, "bad_seq": bad, "entries": entries}


# ------------------------------------------------------------------------------------------------ events
@router.get("/api/progress")
def poll_progress(ctx: Ctx = Depends(get_ctx)):
    by_id, etas = views.snapshot(ctx.work)
    return {"jobs": [dump(views.build_summary(j, d, etas)) for j, d in by_id.values()],
            "progress": [dump(p) for p in views.progress_docs(ctx.work, by_id, etas)],
            "worker": worker_status(ctx.work)}


def _sse(event: str, data) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


class _Cursor:
    """What one SSE client has already been sent (mtimes), so each tick only emits changes."""

    def __init__(self) -> None:
        self.job_sig: dict[str, tuple] = {}
        self.prog_sig: dict[str, tuple] = {}
        self.prog_t: dict[str, float] = {}
        self.batch_sig: dict[str, tuple] = {}
        self.worker_sig: Optional[tuple] = None
        self.bench: Optional[tuple] = None


def _sig(p: Path) -> tuple:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


def collect_events(ctx: Ctx, cur: _Cursor) -> list[bytes]:
    out: list[bytes] = []
    w = worker_status(ctx.work)
    wsig = (w["alive"], w["pid"], w["heartbeat"], json.dumps(w["current"]))
    if wsig != cur.worker_sig:
        cur.worker_sig = wsig
        out.append(_sse("worker", w))
    # Stat each job.json BEFORE reading it: a write landing between the read and the stat would otherwise pair the
    # new signature with the old doc, and that change would never be sent. Stat-first at worst re-sends a doc.
    jobs_dir = ctx.work / "jobs"
    pre_sig = {p.name: _sig(p / "job.json") for p in jobs_dir.iterdir()} if jobs_dir.is_dir() else {}
    jd = queue.list_job_docs(ctx.work)
    by_id = {j.id: (j, d) for j, d in jd}
    etas = None
    for jid, (job, doc) in by_id.items():
        js, ps = pre_sig.get(jid, ()), _sig(job.progress)
        if js != cur.job_sig.get(jid):
            cur.job_sig[jid] = js
            etas = etas if etas is not None else views.etasvc.queue_eta(ctx.work, jd)
            out.append(_sse("job", dump(views.build_summary(job, doc, etas))))
        if ps != cur.prog_sig.get(jid) and any(s.state == "running" for s in doc.stages.values()):
            now = time.monotonic()
            if now - cur.prog_t.get(jid, 0) >= 1.0:           # <= 1 / s / job
                etas = etas if etas is not None else views.etasvc.queue_eta(ctx.work, jd)
                for p in views.progress_docs(ctx.work, {jid: (job, doc)}, etas):
                    out.append(_sse("progress", dump(p)))
                cur.prog_sig[jid], cur.prog_t[jid] = ps, now
    for gone in set(cur.job_sig) - set(by_id):
        cur.job_sig.pop(gone, None)
    seen_b: set[str] = set()
    for b in views.list_batches(ctx.work):
        seen_b.add(b.id)
        bs = _sig(batch_path(b.id, ctx.work))
        if bs != cur.batch_sig.get(b.id):
            cur.batch_sig[b.id] = bs
            etas = etas if etas is not None else views.etasvc.queue_eta(ctx.work, jd)
            out.append(_sse("batch", dump(views.batch_summary(ctx.work, b, etas, by_id))))
    for gone in set(cur.batch_sig) - seen_b:
        cur.batch_sig.pop(gone, None)
        out.append(_sse("batch_deleted", {"id": gone}))
    bs_ = ctx.bench_state
    bsig = (bs_["fraction"], bs_["msg"], bs_["done"])
    if cur.bench is None and bs_["done"]:
        cur.bench = bsig                                       # idle at connect: nothing to say
    elif bsig != cur.bench:
        cur.bench = bsig
        out.append(_sse("bench", {"fraction": bs_["fraction"], "msg": bs_["msg"], "done": bs_["done"],
                                  **({"error": bs_["error"]} if bs_.get("error") else {})}))
    return out


@router.get("/api/events")
async def events(request: Request, ctx: Ctx = Depends(get_ctx), duration: Optional[float] = Query(None, alias="for")):
    """SSE. Extra query `for=<seconds>` ends the stream after that long (tests, curl). A stream without it is an
    open viewer tab: `ctx.viewers` counts them (serve exits once the last one has gone)."""
    async def gen():
        viewer = duration is None
        if viewer:
            ctx.viewer_delta(+1)
        try:
            cur = _Cursor()
            t0 = last_ping = time.monotonic()
            yield b"retry: 3000\n\n"
            while not ctx.shutting_down.is_set():
                g = notify.generation()
                for ev in await run_in_threadpool(collect_events, ctx, cur):
                    yield ev
                now = time.monotonic()
                if duration is not None and now - t0 >= duration:
                    return
                if now - last_ping >= 15:
                    last_ping = now
                    yield b": ping\n\n"
                if await request.is_disconnected():
                    return
                # Wake on a change notification (our own writes, and the worker's via its notify pipe; shutdown
                # sends one too), else re-scan once a second: writes from processes we did not spawn (a CLI
                # worker), heartbeat ageing, the 1/s progress rate limit, and noticing a closed viewer tab.
                tick = 1.0 if duration is None else max(0.0, min(1.0, t0 + duration - now))
                await notify.wait_change_async(g, tick)
        finally:
            if viewer:
                ctx.viewer_delta(-1)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Connection": "keep-alive"})
