"""Review list + visit state, verify report, export trigger and its pre-gate."""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..common.jsonio import atomic_write_json, file_lock, read_json
from ..common.log import audit_append, now_iso
from ..common.paths import JobPaths
from ..contracts import dump
from ..contracts.api import ExportRequest, VisitRequest
from ..contracts.models import ReviewDoc, ReviewState
from ..pipeline import QueueError, docs, queue
from . import views
from .core import NAME_RE, ApiError, Ctx, get_ctx
from .routes_jobs import queue_error

router = APIRouter()
PRIO = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _state(job: JobPaths) -> ReviewState:
    try:
        return ReviewState.model_validate(read_json(job.review_state))
    except (OSError, ValueError):
        return ReviewState()


def review_items(job: JobPaths) -> list[dict]:
    """review.json items + verify residuals as P0 `residual` items, with visit/resolution state, sorted."""
    items: list[dict] = []
    try:
        items = [i.model_dump(mode="json") for i in ReviewDoc.model_validate(read_json(job.review)).items]
    except (OSError, ValueError):
        pass
    rep, cur = docs.verify_report(job)
    if rep is not None:
        for k, r in enumerate(rep.residuals):
            items.append({"id": f"res-{r.n}-{k}", "prio": "P0", "kind": "residual", "obj": None, "n0": r.n, "n1": r.n,
                          "box": list(r.box), "note": f"validator hit score {r.score:.2f}, covered {r.covered:.0%}" +
                          ("" if cur else " (older verify run)")})
    st = _state(job)
    for it in items:
        it["visited"] = it["id"] in st.visited or it["id"] in st.resolved
        it["resolution"] = st.resolved.get(it["id"], {}).get("resolution")
        if it["id"] in st.resolved and st.resolved[it["id"]].get("reason"):
            it["reason"] = st.resolved[it["id"]]["reason"]
    items.sort(key=lambda i: (PRIO[i["prio"]], i["n0"], i["id"]))
    return items


@router.get("/api/jobs/{jid}/review")
def get_review(jid: str, ctx: Ctx = Depends(get_ctx)):
    return {"items": review_items(ctx.job(jid))}


@router.post("/api/jobs/{jid}/review/visit")
def visit(jid: str, req: VisitRequest, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    if req.item_id not in {i["id"] for i in review_items(job)}:
        raise ApiError(404, "no_such_item", req.item_id)
    with file_lock(job.root / ".review.lock"):
        st = _state(job)
        st.visited[req.item_id] = now_iso()
        if req.resolution:
            st.resolved[req.item_id] = {"resolution": req.resolution, "reason": req.reason[:500]}
        atomic_write_json(job.review_state, st)
    audit_append(job, "ui", "review.visit", {"item": req.item_id, "resolution": req.resolution})
    return {"ok": True}


@router.get("/api/jobs/{jid}/verify")
def get_verify(jid: str, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    rep, cur = docs.verify_report(job)
    if rep is None:
        raise ApiError(404, "no_verify", "no verify report yet")
    return JSONResponse(dump(rep), headers={"X-Verify-Current": "1" if cur else "0"})


# ------------------------------------------------------------------------------------------------ export
def gate_problems(job: JobPaths) -> list[str]:
    """What is already known to block an export (the export stage re-checks everything, incl. the source hash)."""
    out: list[str] = []
    rep, cur = docs.verify_report(job)
    if rep is not None and cur and rep.status == "fail":
        out.append("verify report for the current render is FAIL")
    items = review_items(job)
    p0 = [i for i in items if i["prio"] == "P0" and not i["resolution"]]
    if p0:
        out.append(f"{len(p0)} open P0 review item(s)")
    p1 = [i for i in items if i["prio"] == "P1" and not i["visited"]]
    if p1:
        out.append(f"{len(p1)} P1 review item(s) not visited")
    return out


def export_args(ctx: Ctx, job: JobPaths, args: dict) -> dict:
    """Validate/normalise export stage args (also used by POST /run with stages=["export"])."""
    dest = ctx.safe_path(str(args.get("dest_dir", "")), must_exist=True)
    if not dest.is_dir():
        raise ApiError(422, "bad_dest", "dest_dir is not a directory")
    if not os.access(dest, os.W_OK):
        raise ApiError(422, "bad_dest", "dest_dir is not writable")
    name = str(args.get("name", "") or "")
    if name and not NAME_RE.match(name):
        raise ApiError(422, "bad_name", "name: letters, digits, . _ - only")
    return {"dest_dir": str(dest), "name": name, "include_report": bool(args.get("include_report", False))}


@router.post("/api/jobs/{jid}/export")
def export(jid: str, req: ExportRequest, ctx: Ctx = Depends(get_ctx)):
    job = ctx.job(jid)
    args = export_args(ctx, job, req.model_dump())
    problems = gate_problems(job)
    if problems:
        raise ApiError(409, "export_gate", "; ".join(problems))
    try:
        queue.enqueue(job, ["export"], priority=queue.INTERACTIVE_PRIORITY, args=args)
    except QueueError as e:
        raise queue_error(e)
    return dump(views.job_summary(ctx.work, job))
