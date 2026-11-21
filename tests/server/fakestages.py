"""Fake stage functions for WS-SERVER tests. Behaviour per stage comes from BEHAVIOUR (in-process) or the JSON in
$FAKE_BEHAVIOUR (worker subprocesses); every call is appended to $FAKE_LOG (one "<job>:<stage>" line) if set."""
from __future__ import annotations

import json
import os
import threading
import time

from videoredact.common.progress import Cancelled, StageError, StageResult
from videoredact.contracts.models import STAGES

BEHAVIOUR: dict[str, dict] = {}
CALLS: list[tuple[str, str]] = []
GATES: dict[str, threading.Event] = {}      # stage -> event the fake waits for (in-process tests)


def _behaviour(stage: str) -> dict:
    b = dict(BEHAVIOUR.get(stage, {}))
    env = os.environ.get("FAKE_BEHAVIOUR")
    if env:
        b.update(json.loads(env).get(stage, {}))
    return b


def make(stage: str):
    def fn(job, settings, progress, cancel, **args):
        CALLS.append((job.id, stage))
        log = os.environ.get("FAKE_LOG")
        if log:
            with open(log, "a") as f:
                f.write(f"{job.id}:{stage} pid={os.getpid()}\n")
        b = _behaviour(stage)
        if b.get("notimpl"):
            raise NotImplementedError(f"fake {stage}")
        steps = int(b.get("steps", 3))
        delay = float(b.get("delay", 0.0))
        gate = GATES.get(stage)
        for i in range(steps):
            progress(i, steps, f"{stage} {i}")
            if gate is not None:
                while not gate.wait(0.05):
                    if cancel.is_set():
                        raise Cancelled()
            end = time.monotonic() + delay / max(1, steps)
            while time.monotonic() < end:
                if cancel.is_set():
                    raise Cancelled()
                time.sleep(0.02)
            if cancel.is_set():
                raise Cancelled()
        if b.get("fail"):
            raise StageError(str(b["fail"]), 3)
        out = job.root / "fake" / f"{stage}.txt"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"args": args}))
        progress(steps, steps, "done")
        return StageResult(outputs=[f"fake/{stage}.txt"], stats={"fake": True, "args": args})
    fn.__name__ = f"fake_{stage}"
    return fn


def fakes(only=None) -> dict:
    return {s: make(s) for s in STAGES if only is None or s in only}


def register(reg) -> None:           # VIDEOREDACT_STAGE_PLUGIN=fakestages (worker subprocess tests)
    for s, f in fakes().items():
        reg.set_override(s, f)
