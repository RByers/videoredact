"""Progress / cancel conventions for stage functions (CONTRACTS.md §7).

progress(done, total, msg="") -> None   call at least once per second of work, never more than ~10x/s needed
cancel.is_set() -> bool                  poll at least once per second; on True raise Cancelled
A stage either returns a StageResult with its outputs fully written (atomically), or raises.
"""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol


class Cancelled(Exception):
    """Raised by a stage when cancel.is_set(); partial outputs must not be left under final names."""


class StageError(Exception):
    """Expected, user-facing failure (unsupported input, integrity check). `code` = CLI exit code."""

    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


class UnsupportedInput(StageError):
    def __init__(self, msg: str):
        super().__init__(msg, 4)


class IntegrityError(StageError):
    def __init__(self, msg: str):
        super().__init__(msg, 5)


ProgressFn = Callable[..., None]


class CancelToken(Protocol):
    def is_set(self) -> bool: ...


def null_progress(done: float, total: float, msg: str = "") -> None:
    pass


NEVER_CANCEL = threading.Event()


def check_cancel(cancel: CancelToken | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


@dataclass
class StageResult:
    outputs: list[str] = field(default_factory=list)      # job-relative paths written
    stats: dict[str, Any] = field(default_factory=dict)   # free-form numbers for history/ETA/UI


class FileCancel:
    """Cancel token backed by a flag file (jobs/<id>/CANCEL), checked at most every 0.5 s, and at once after a
    change notification in this process (common.notify; cancel_job sends one)."""

    def __init__(self, flag: Path, event: threading.Event | None = None):
        self.flag, self.event, self._t, self._v, self._g = flag, event, 0.0, False, -1

    def is_set(self) -> bool:
        from . import notify
        if self.event is not None and self.event.is_set():
            return True
        now, g = time.monotonic(), notify.generation()
        if now - self._t > 0.5 or g != self._g:
            self._t, self._v, self._g = now, self.flag.exists(), g
        return self._v


class ConsoleProgress:
    """CLI progress printer (stderr, throttled)."""

    def __init__(self, label: str, every_s: float = 1.0):
        self.label, self.every, self.t = label, every_s, 0.0

    def __call__(self, done: float, total: float, msg: str = "") -> None:
        now = time.monotonic()
        if now - self.t < self.every and done < total:
            return
        self.t = now
        pct = 100.0 * done / total if total else 0.0
        print(f"\r[{self.label}] {pct:5.1f}% {msg[:60]:<60}", end="" if done < total else "\n", file=sys.stderr,
              flush=True)
