"""Server-side plan editing: revision checks, apply_ops, plan.ops.jsonl, undo/redo stacks (CONTRACTS 5.4, 9).

plan.ops.jsonl line = {rev, t, actor, ops, inverse, [undone_of | redone_of], [note]}: one per accepted request,
`rev` = the plan revision it produced. Undo of entry E applies E.inverse and logs {ops: E.inverse, inverse: <redo
ops>, undone_of: E.rev}; redo applies the redo ops of the last undo and logs {redone_of}. The stacks are rebuilt
by replaying the log (so they survive a server restart); a new ordinary edit clears the redo stack."""
from __future__ import annotations

import json
import math
import re
from typing import Any, Optional

from pydantic import ValidationError

from ..common.jsonio import atomic_write_json, file_lock, sha256_json
from ..common.log import audit_append, now_iso
from ..common.paths import JobPaths
from ..common.plan import OpError, apply_ops
from ..contracts.models import PlanDoc
from ..pipeline import docs, upd
from .core import ApiError, Ctx

NEW_ID = "m?"          # sentinel: "allocate me the next free m<k>"
_M_RE = re.compile(r"^m(\d+)$")


def read_log(job: JobPaths) -> list[dict]:
    out = []
    if not job.plan_ops.exists():
        return out
    for line in job.plan_ops.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue                    # a torn last line (crash mid-append) is ignored
    return out


def stacks(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    undo: list[dict] = []
    redo: list[dict] = []
    for e in entries:
        if "undone_of" in e:
            if undo:
                undo.pop()
            redo.append(e)
        elif "redone_of" in e:
            if redo:
                redo.pop()
            undo.append(e)
        else:
            undo.append(e)
            redo.clear()
    return undo, redo


def can_undo_redo(job: JobPaths, rev: int) -> tuple[bool, bool]:
    entries = read_log(job)
    if entries and entries[-1]["rev"] != rev:          # log belongs to another plan generation: ignore
        return False, False
    u, r = stacks(entries)
    return bool(u), bool(r)


def next_m_id(ctx: Ctx, job: JobPaths, plan: dict) -> str:
    """m<k>, k = max(existing m ids, ids already handed out by follow-*) + 1."""
    ks = [int(m.group(1)) for o in plan["objects"] if (m := _M_RE.match(o["id"]))]
    k = max([*ks, ctx.reserved_ids.get(job.id, 0)], default=0) + 1
    ctx.reserved_ids[job.id] = k
    return f"m{k}"


def _resolve_ids(ctx: Ctx, job: JobPaths, plan: dict, ops: list[dict]) -> None:
    for op in ops:
        if op["op"] == "put" and op["object"]["id"] == NEW_ID:
            op["object"]["id"] = next_m_id(ctx, job, plan)
        elif op["op"] == "split" and op.get("new_id") == NEW_ID:
            op["new_id"] = next_m_id(ctx, job, plan)


def _check_objects(plan: dict, changed: list[str]) -> None:
    n_frames = plan["video"]["n_frames"]
    ids = [o["id"] for o in plan["objects"]]
    if len(set(ids)) != len(ids):
        raise ApiError(422, "invalid_op", "duplicate object ids")
    for o in plan["objects"]:
        if o["id"] not in changed:
            continue
        if not o["keys"]:
            raise ApiError(422, "invalid_op", f"{o['id']}: no keys")
        ns = [k[0] for k in o["keys"]]
        if ns != sorted(set(ns)):
            raise ApiError(422, "invalid_op", f"{o['id']}: keys must be sorted with unique n")
        for k in o["keys"]:
            if not (0 <= k[0] < n_frames):
                raise ApiError(422, "invalid_op", f"{o['id']}: key frame {k[0]} outside 0..{n_frames - 1}")
            if not all(math.isfinite(v) for v in k[1:5]) or k[3] <= k[1] or k[4] <= k[2]:
                raise ApiError(422, "invalid_op", f"{o['id']}: key box at {k[0]} is empty or not finite")
        if o.get("span") is not None:
            s0, s1 = o["span"]
            if not (0 <= s0 <= s1 < n_frames):
                raise ApiError(422, "invalid_op", f"{o['id']}: span outside the video")


def _apply(ctx: Ctx, job: JobPaths, base_rev: int, ops: list[dict], kind: str, actor_note: str = "",
           ref: Optional[dict] = None) -> dict:
    """Common tail of edit / undo / redo. Caller holds the plan lock and has checked the revision."""
    cur = docs.plan_doc(job)
    plan = cur.model_dump(mode="json", by_alias=True)
    _resolve_ids(ctx, job, plan, ops)
    try:
        new, inverse, changed = apply_ops(plan, ops)
    except OpError as e:
        raise ApiError(422, "invalid_op", str(e))
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise ApiError(422, "invalid_op", f"malformed op: {e.__class__.__name__}: {e}")
    _check_objects(new, changed)
    new["rev"] = plan["rev"] + 1
    try:
        doc = PlanDoc.model_validate(new)
    except ValidationError as e:
        raise ApiError(422, "invalid_op", f"resulting plan is invalid: {e.errors()[0]['msg']}")
    atomic_write_json(job.plan, doc)
    entry = {"rev": doc.rev, "t": now_iso(), "actor": "ui", "ops": ops, "inverse": inverse, **(ref or {})}
    if actor_note:
        entry["note"] = actor_note[:200]
    with open(job.plan_ops, "a") as f:
        f.write(json.dumps(entry, separators=(",", ":")) + "\n")
        f.flush()

    def stale(d) -> None:
        for s in ("render", "verify", "export"):
            if d.stages[s].state == "done":
                d.stages[s].state = "stale"
    upd(job, stale)
    event = "plan.undo" if kind != "edit" else "plan.ops"
    audit_append(job, "ui", event, {"rev": doc.rev, "kind": kind, "n_ops": len(ops),
                                    "ops": sorted({o["op"] for o in ops}), "changed": changed[:50]})
    undo, redo = can_undo_redo(job, doc.rev)
    return {"rev": doc.rev, "plan_sha256": sha256_json(doc), "changed": changed, "can_undo": undo, "can_redo": redo}


def _guard(job: JobPaths, base_rev: int):
    cur = docs.plan_doc(job)
    if cur is None:
        raise ApiError(404, "no_plan", "the plan stage has not produced plan.json yet")
    if cur.rev != base_rev:
        raise ApiError(409, "stale_rev", str(cur.rev))
    return cur


def edit(ctx: Ctx, job: JobPaths, base_rev: int, ops: list[Any], note: str = "") -> dict:
    ops = [o.model_dump(mode="json", by_alias=True) if hasattr(o, "model_dump") else o for o in ops]
    if not ops:
        raise ApiError(422, "invalid_op", "no ops")
    with file_lock(job.root / ".plan.lock"):
        _guard(job, base_rev)
        return _apply(ctx, job, base_rev, ops, "edit", note)


def undo(ctx: Ctx, job: JobPaths, base_rev: int) -> dict:
    with file_lock(job.root / ".plan.lock"):
        cur = _guard(job, base_rev)
        entries = read_log(job)
        u, _ = stacks(entries) if not entries or entries[-1]["rev"] == cur.rev else ([], [])
        if not u:
            raise ApiError(409, "nothing_to_undo", "")
        top = u[-1]
        return _apply(ctx, job, base_rev, json.loads(json.dumps(top["inverse"])), "undo",
                      ref={"undone_of": top["rev"]})


def redo(ctx: Ctx, job: JobPaths, base_rev: int) -> dict:
    with file_lock(job.root / ".plan.lock"):
        cur = _guard(job, base_rev)
        entries = read_log(job)
        _, r = stacks(entries) if not entries or entries[-1]["rev"] == cur.rev else ([], [])
        if not r:
            raise ApiError(409, "nothing_to_redo", "")
        top = r[-1]
        return _apply(ctx, job, base_rev, json.loads(json.dumps(top["inverse"])), "redo",
                      ref={"redone_of": top["rev"]})
