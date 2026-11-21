"""Per-stage log files and the hash-chained audit log (CONTRACTS.md §6). Logs never contain pixels or
source metadata values: ids, frame numbers, boxes, hashes, timings only."""
from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from .jsonio import file_lock
from .paths import JobPaths

GENESIS = "0" * 64


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def stage_logger(job: JobPaths, stage: str) -> logging.Logger:
    """Logger writing to jobs/<id>/logs/<stage>.log (appends; one handler per file)."""
    name = f"videoredact.{job.id}.{stage}"
    lg = logging.getLogger(name)
    path = job.log(stage)
    if not any(getattr(h, "baseFilename", None) == str(path) for h in lg.handlers):
        path.parent.mkdir(parents=True, exist_ok=True)
        h = logging.FileHandler(path)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
        lg.propagate = False
    return lg


def _entry_hash(prev: str, body: dict[str, Any]) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()).hexdigest()


def audit_append(job: JobPaths, actor: str, event: str, args: dict[str, Any] | None = None) -> dict:
    """Append {seq,t,actor,event,args,prev,h}; h = sha256(prev + canonical json of the other fields)."""
    with file_lock(job.root / ".audit.lock"):
        prev, seq = GENESIS, 0
        if job.audit.exists():
            lines = job.audit.read_text().splitlines()
            if lines:
                last = json.loads(lines[-1])
                prev, seq = last["h"], last["seq"] + 1
        body = {"seq": seq, "t": now_iso(), "actor": actor, "event": event, "args": args or {}, "prev": prev}
        body["h"] = _entry_hash(prev, body)
        with open(job.audit, "a") as f:
            f.write(json.dumps(body, separators=(",", ":")) + "\n")
        return body


def audit_check(path: Path) -> tuple[bool, int | None]:
    """(ok, first bad seq). Any edited, removed or reordered line breaks the chain."""
    prev = GENESIS
    for i, line in enumerate(Path(path).read_text().splitlines()):
        e = json.loads(line)
        h = e.pop("h", None)
        if e.get("seq") != i or e.get("prev") != prev or _entry_hash(prev, e) != h:
            return False, i
        prev = h
    return True, None
