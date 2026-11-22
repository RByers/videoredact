"""Per-job data: media (range), index, motion, plan + ops, detections, preview frame, thumbnails, follow-*."""
from __future__ import annotations

import gzip
import hashlib
import json
import threading
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response

from ..common.jsonio import read_json
from ..common.plan import box_at, shot_bounds
from ..common.progress import Cancelled, StageError
from ..contracts import dump
from ..contracts.api import FollowObjectRequest, FollowResponse, FollowSceneRequest, OpsRequest, OpsResponse
from ..contracts.models import PlanObject, _M
from ..pipeline import docs, registry
from . import planops, thumbs
from .core import OID_RE, ApiError, Ctx, get_ctx

router = APIRouter()


def _not_impl(e: NotImplementedError) -> ApiError:
    return ApiError(501, "not_implemented", str(e))


# ------------------------------------------------------------------------------------------------ media / docs
def _file(request: Request, path: Path, media_type: str, code: str, headers: Optional[dict] = None):
    if not path.is_file():
        raise ApiError(404, code, "not available for this job")
    return FileResponse(path, media_type=media_type, headers=headers)      # Range / 206 / 416 handled by Starlette


@router.get("/api/jobs/{jid}/proxy.mp4")
def proxy(jid: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    return _file(request, ctx.job(jid).proxy, "video/mp4", "no_proxy")


@router.get("/api/jobs/{jid}/render.mp4")
def render_video(jid: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    meta = docs.render_meta(job)
    cur = bool(meta and meta.plan_sha256 == docs.plan_sha(job))
    return _file(request, job.render_out, "video/mp4", "no_render", {"X-Render-Current": "1" if cur else "0"})


@router.get("/api/jobs/{jid}/index")
def index(jid: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    return _file(request, ctx.job(jid).index, "application/json", "no_index")


@router.get("/api/jobs/{jid}/motion")
def motion(jid: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    return _file(request, ctx.job(jid).motion, "application/json", "no_motion")


# ------------------------------------------------------------------------------------------------ plan
@router.get("/api/jobs/{jid}/plan")
def get_plan(jid: str, request: Request, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    plan = docs.plan_doc(job)
    if plan is None:
        raise ApiError(404, "no_plan", "the plan stage has not produced plan.json yet")
    etag = f'"rev-{plan.rev}"'
    undo, redo = planops.can_undo_redo(job, plan.rev)
    hdr = {"ETag": etag, "X-Can-Undo": "1" if undo else "0", "X-Can-Redo": "1" if redo else "0"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=hdr)
    return JSONResponse(dump(plan), headers=hdr)


@router.post("/api/jobs/{jid}/plan/ops")
def plan_ops(jid: str, req: OpsRequest, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    return OpsResponse(**planops.edit(ctx, job, req.base_rev, req.ops, req.actor_note)).model_dump()


class _BaseRev(_M):          # {"base_rev": n}
    base_rev: int


@router.post("/api/jobs/{jid}/plan/undo")
def plan_undo(jid: str, req: _BaseRev, ctx: Ctx = Depends(get_ctx)):
    return OpsResponse(**planops.undo(ctx, ctx.job(jid), req.base_rev)).model_dump()


@router.post("/api/jobs/{jid}/plan/redo")
def plan_redo(jid: str, req: _BaseRev, ctx: Ctx = Depends(get_ctx)):
    return OpsResponse(**planops.redo(ctx, ctx.job(jid), req.base_rev)).model_dump()


# ------------------------------------------------------------------------------------------------ detections
_det_cache: dict[str, tuple[tuple, dict[int, list]]] = {}
_det_lock = threading.Lock()


def _load_detector(path: Path) -> dict[int, list]:
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    with _det_lock:
        hit = _det_cache.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    rows: dict[int, list] = {}
    with gzip.open(path, "rt") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                rows[int(r["n"])] = r["d"]
    with _det_lock:
        if len(_det_cache) > 8:
            _det_cache.pop(next(iter(_det_cache)))
        _det_cache[str(path)] = (sig, rows)
    return rows


@router.get("/api/jobs/{jid}/detections")
def detections(jid: str, frm: Optional[int] = Query(None, alias="from"), to: Optional[int] = None,
               min: float = 0.1, max: float = 1.0, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    files = sorted(job.detect_dir.glob("*.jsonl.gz")) if job.detect_dir.is_dir() else []
    frames: dict[str, list] = {}
    for p in files:
        try:
            rows = _load_detector(p)
        except (OSError, ValueError, EOFError):
            continue
        for n, boxes in rows.items():
            if (frm is not None and n < frm) or (to is not None and n > to):
                continue
            sel = [b for b in boxes if min <= b[4] <= max]
            if sel:
                frames.setdefault(str(n), []).extend(sel)
    return {"frames": dict(sorted(frames.items(), key=lambda kv: int(kv[0])))}


# ------------------------------------------------------------------------------------------------ frames
def _check_frame(job, n: int) -> None:
    ix = docs.index_doc(job)
    if ix is None:
        raise ApiError(404, "no_index", "ingest has not finished")
    if not (0 <= n < ix.n_frames):
        raise ApiError(404, "no_such_frame", f"frame {n} outside 0..{ix.n_frames - 1}")


def _preview(ctx: Ctx, job, n: int, mode: str) -> np.ndarray:
    with ctx.preview_lock:
        try:
            return registry.get("preview_frame")(job, n, mode)
        except NotImplementedError as e:
            raise _not_impl(e)
        except StageError as e:
            raise ApiError(409, "preview_failed", str(e))
        except FileNotFoundError as e:
            raise ApiError(404, "not_available", str(e))


def _resize(img: np.ndarray, w: Optional[int] = None, max_side: Optional[int] = None) -> np.ndarray:
    h0, w0 = img.shape[:2]
    if w:
        scale = w / w0
    elif max_side and max(h0, w0) > max_side:
        scale = max_side / max(h0, w0)
    else:
        return img
    nw, nh = max(1, round(w0 * scale)), max(1, round(h0 * scale))
    return cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_NEAREST)


@router.get("/api/jobs/{jid}/frame/{n}.png")
def frame_png(jid: str, n: int, mode: str = Query("final", pattern="^(final|source)$"), crop: Optional[str] = None,
              w: Optional[int] = Query(None, ge=8, le=4096), ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    _check_frame(job, n)
    img = _preview(ctx, job, n, mode)
    if crop:
        try:
            x0, y0, x1, y1 = (int(round(float(v))) for v in crop.split(","))
        except ValueError:
            raise ApiError(422, "bad_crop", "crop=x0,y0,x1,y1")
        H, W = img.shape[:2]
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        if x1 - x0 < 1 or y1 - y0 < 1:
            raise ApiError(422, "bad_crop", "empty crop")
        img = img[y0:y1, x0:x1]
    img = _resize(img, w)
    ok, buf = cv2.imencode(".png", cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_RGB2BGR))
    if not ok:
        raise ApiError(500, "encode_failed", "png")
    return Response(buf.tobytes(), media_type="image/png")


def _thumb_key(ctx: Ctx, jid: str, oid: str, n: Optional[int]):
    job = ctx.job(jid)
    plan = docs.plan_doc(job)
    if plan is None or not OID_RE.match(oid):
        raise ApiError(404, "no_such_object", oid)
    obj = next((o for o in plan.objects if o.id == oid), None)
    if obj is None:
        raise ApiError(404, "no_such_object", oid)
    if n is None:
        n = obj.keys[len(obj.keys) // 2][0]                   # the object's middle key
    _check_frame(job, n)
    box = box_at(obj.model_dump(mode="json", by_alias=True), n)
    if box is None:                                           # outside its span: nearest key
        k = min(obj.keys, key=lambda k: abs(k[0] - n))
        box = k[1:5]
    return _prefetch(job, plan), thumbs.thumb_key(oid, n, box)


def _prefetch(job, plan) -> thumbs.JobThumbs:
    """Queue every object's default thumbnail (once per plan version) on the job's thumbnail sweep."""
    jt = thumbs.for_job(job)
    jt.prefetch(plan, [thumbs.thumb_key(o.id, o.keys[len(o.keys) // 2][0], o.keys[len(o.keys) // 2][1:5])
                       for o in plan.objects])
    return jt


@router.post("/api/jobs/{jid}/thumbs", status_code=204)
def prefetch_thumbs(jid: str, ctx: Ctx = Depends(get_ctx)):
    """Start the thumbnail sweep now (the review screen calls this on open, before the objects list asks)."""
    job = ctx.job(jid)
    plan = docs.plan_doc(job)
    if plan is None:
        raise ApiError(404, "no_plan", "no plan yet")
    _prefetch(job, plan)
    return Response(status_code=204)


@router.get("/api/jobs/{jid}/thumb/{oid}.jpg")
async def thumb(jid: str, oid: str, request: Request, n: Optional[int] = None, ctx: Ctx = Depends(get_ctx)):
    """Crop of the object at frame n (default: its middle key), from the job's batched thumbnail sweep
    (server.thumbs). ETag = the (object, frame, box) key, so a re-rendered list revalidates without any decoding."""
    jt, key = await run_in_threadpool(_thumb_key, ctx, jid, oid, n)
    etag = '"' + hashlib.sha1(repr(key).encode()).hexdigest()[:20] + '"'
    hdrs = {"Cache-Control": "private, no-cache", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=hdrs)
    return Response(await jt.get(key), media_type="image/jpeg", headers=hdrs)


# ------------------------------------------------------------------------------------------------ follow
def _validate_box(job, n: int, box) -> int:
    ix = docs.index_doc(job)
    if ix is None:
        raise ApiError(409, "no_index", "ingest has not finished")
    if not (0 <= n < ix.n_frames):
        raise ApiError(422, "bad_frame", f"frame {n} outside 0..{ix.n_frames - 1}")
    x0, y0, x1, y1 = box
    if not (x1 > x0 and y1 > y0):
        raise ApiError(422, "bad_box", "box must have x1 > x0 and y1 > y0")
    return ix.n_frames


@router.post("/api/jobs/{jid}/follow-scene")
def follow_scene(jid: str, req: FollowSceneRequest, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    if not job.motion.is_file():
        raise ApiError(409, "no_motion", "motion analysis was skipped or has not run for this job")
    n_frames = _validate_box(job, req.n, req.box)
    try:
        cuts = read_json(job.motion).get("cuts", [])
    except (OSError, ValueError):
        raise ApiError(409, "no_motion", "motion.json is unreadable")
    s0, s1 = shot_bounds(req.n, n_frames, cuts)
    n0 = s0 if req.n0 is None else req.n0
    n1 = s1 if req.n1 is None else req.n1
    if not (0 <= n0 <= req.n <= n1 < n_frames):
        raise ApiError(422, "bad_span", "need 0 <= n0 <= n <= n1 < n_frames")
    plan = docs.plan_doc(job)
    if plan is None:
        raise ApiError(404, "no_plan", "no plan yet")
    oid = planops.next_m_id(ctx, job, plan.model_dump(mode="json", by_alias=True))
    obj = PlanObject(id=oid, cls=req.cls, origin="manual", follow="scene", style=req.style, span=(n0, n1),
                     keys=[(req.n, *req.box, "manual", 0.0)])
    return dump(FollowResponse(object=obj))


@router.post("/api/jobs/{jid}/follow-object")
def follow_object(jid: str, req: FollowObjectRequest, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    _validate_box(job, req.n, req.box)
    if not (0.5 <= req.max_s <= 60):
        raise ApiError(422, "bad_request", "max_s must be within 0.5..60")
    plan = docs.plan_doc(job)
    if plan is None:
        raise ApiError(404, "no_plan", "no plan yet")
    watchdog = threading.Event()
    timer = threading.Timer(max(30.0, req.max_s * 4), watchdog.set)
    timer.daemon = True
    timer.start()
    try:
        with ctx.follow_lock:                                 # one tracker run at a time (CPU bound)
            keys, lost, stopped = registry.get("follow_object")(job, req.n, req.box, req.direction, req.max_s,
                                                                 lambda *a, **k: None, watchdog)
    except NotImplementedError as e:
        raise _not_impl(e)
    except Cancelled:
        raise ApiError(409, "tracking_timeout", "follow-object was cancelled")
    except StageError as e:
        raise ApiError(409, "tracking_failed", str(e))
    finally:
        timer.cancel()
    if not keys:
        raise ApiError(409, "tracking_failed", "the tracker returned no boxes")
    oid = planops.next_m_id(ctx, job, plan.model_dump(mode="json", by_alias=True))
    try:
        obj = PlanObject(id=oid, cls=req.cls, origin="follow_object", follow="object", keys=[tuple(k) for k in keys])
    except ValueError as e:
        raise ApiError(500, "bad_tracker_output", str(e))
    return dump(FollowResponse(object=obj, lost=list(lost), stopped=dict(stopped)))
