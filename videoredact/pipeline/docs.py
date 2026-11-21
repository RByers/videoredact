"""Small cached readers shared by pipeline and server: plan hash, verify-report currency, index. Cache key =
(mtime_ns, size), so a document replaced by atomic rename is re-read and an unchanged one is parsed once.
Returned objects are shared: never mutate them."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from ..common.jsonio import read_json, sha256_json
from ..common.paths import JobPaths
from ..contracts.models import IndexDoc, PlanDoc, RenderMeta, VerifyReport

_cache: dict[str, tuple[tuple[int, int], Any]] = {}
_lock = threading.Lock()


def cached(path: Path, loader: Callable[[Path], Any], tag: str = "") -> Any:
    """loader(path) result, cached by file signature; None if the file is missing or unreadable."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    key = f"{path}|{tag}"
    with _lock:
        hit = _cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        val = loader(path)
    except (ValueError, OSError):
        return None
    with _lock:
        if len(_cache) > 400:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (sig, val)
    return val


def plan_doc(job: JobPaths) -> Optional[PlanDoc]:
    return cached(job.plan, lambda p: PlanDoc.model_validate(read_json(p)))


def plan_sha(job: JobPaths) -> Optional[str]:
    """common.jsonio.sha256_json of the current plan (the value render/meta.json and verify report carry)."""
    return cached(job.plan, lambda p: sha256_json(PlanDoc.model_validate(read_json(p))), tag="sha")


def index_doc(job: JobPaths) -> Optional[IndexDoc]:
    return cached(job.index, lambda p: IndexDoc.model_validate(read_json(p)))


def render_meta(job: JobPaths) -> Optional[RenderMeta]:
    return cached(job.render_meta, lambda p: RenderMeta.model_validate(read_json(p)))


def verify_report(job: JobPaths) -> tuple[Optional[VerifyReport], bool]:
    """(report or None, current). Current iff report.render_sha256 == render/meta.sha256 and report.plan_sha256 ==
    render/meta.plan_sha256 == sha256_json(current plan) (CONTRACTS 5.8)."""
    rep = cached(job.verify_report, lambda p: VerifyReport.model_validate(read_json(p)))
    if rep is None:
        return None, False
    meta = render_meta(job)
    psha = plan_sha(job)
    cur = bool(meta and psha and rep.render_sha256 == meta.sha256 and rep.plan_sha256 == psha
               and meta.plan_sha256 == psha)
    return rep, cur


def verify_pass(job: JobPaths) -> bool:
    rep, cur = verify_report(job)
    return bool(rep and cur and rep.status == "pass")
