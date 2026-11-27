"""Server context, API errors and path-safety helpers."""
from __future__ import annotations

import os
import re
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fastapi import Request

from ..common.paths import JobPaths

JID_RE = re.compile(r"^j_[A-Za-z0-9]{1,32}$")
BID_RE = re.compile(r"^b_[A-Za-z0-9_]{1,40}$")
OID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


class ApiError(Exception):
    """Rendered as {"error": code, "detail": text} with the HTTP status."""

    def __init__(self, status: int, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.status, self.code, self.detail = status, code, detail


def _default_samples() -> Optional[Path]:
    raw = os.environ.get("VIDEOREDACT_SAMPLES")
    p = Path(raw) if raw else Path(os.environ.get("VIDEOREDACT_ROOT") or Path(__file__).resolve().parents[2]) / "samples"
    return p if p.is_dir() else None


def _default_exports() -> Optional[Path]:
    raw = os.environ.get("VIDEOREDACT_EXPORTS")
    p = Path(raw) if raw else Path(os.environ.get("VIDEOREDACT_ROOT") or Path(__file__).resolve().parents[2]) / "exports"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return p


@dataclass
class Ctx:
    work: Path
    token: str
    dev: bool = False
    port: Optional[int] = None                       # set by serve(); None = accept any port on a loopback host
    # VIDEOREDACT_VOLUMES: a folder whose subfolders stand in for mounted sticks (demos / tests without hardware)
    volumes_root: Path = field(default_factory=lambda: Path(os.environ.get("VIDEOREDACT_VOLUMES") or "/Volumes"))
    # Bundled sample clips (read-only source for demos): $VIDEOREDACT_SAMPLES, else <root>/samples when it exists
    samples_dir: Optional[Path] = field(default_factory=lambda: _default_samples())
    # Local export folder for trying export without a stick: $VIDEOREDACT_EXPORTS, else <root>/exports (created)
    exports_dir: Optional[Path] = field(default_factory=lambda: _default_exports())
    extra_roots: list[Path] = field(default_factory=list)
    extra_dest_roots: list[Path] = field(default_factory=list)   # test hook: additional export destinations
    reserved_ids: dict[str, int] = field(default_factory=dict)
    bench_thread: Optional[threading.Thread] = None
    shutting_down: threading.Event = field(default_factory=threading.Event)   # set on ^C / SIGTERM: SSE streams end
    # Open app event streams (/api/events without `for`): one per open viewer tab. serve() exits when it drops to 0.
    viewers: int = 0
    viewers_changed: threading.Condition = field(default_factory=threading.Condition)
    bench_state: dict = field(default_factory=lambda: {"running": False, "fraction": 0.0, "msg": "", "done": True})
    follow_lock: threading.Semaphore = field(default_factory=lambda: threading.Semaphore(1))
    preview_lock: threading.Semaphore = field(default_factory=lambda: threading.Semaphore(2))

    def viewer_delta(self, d: int) -> None:
        with self.viewers_changed:
            self.viewers += d
            self.viewers_changed.notify_all()

    def _real(self, roots) -> list[Path]:
        out = []
        for r in roots:
            try:
                out.append(Path(os.path.realpath(r)))
            except OSError:
                continue
        return out

    def allowed_roots(self) -> list[Path]:
        """Source roots the API may read: mounted volumes (/Volumes and the VIDEOREDACT_VOLUMES stand-in), the work
        root and test-only extras. NOT $HOME."""
        return self._real([Path("/Volumes"), self.volumes_root, self.work, *([self.samples_dir] if self.samples_dir else []), *([self.exports_dir] if self.exports_dir else []), *self.extra_roots])

    def dest_roots(self) -> list[Path]:
        """Export destinations: removable volumes only (/Volumes + VIDEOREDACT_VOLUMES folders)."""
        return self._real([Path("/Volumes"), self.volumes_root, *([self.exports_dir] if self.exports_dir else []), *self.extra_dest_roots])

    def safe_dest(self, raw: str) -> Path:
        real = self.safe_path(raw, must_exist=True)
        if not any(real == r or real.is_relative_to(r) for r in self.dest_roots()):
            raise ApiError(403, "path_not_allowed", "export destination must be a mounted volume")
        return real

    def safe_path(self, raw: str, must_exist: bool = False) -> Path:
        """Resolve `raw` (absolute) and require it to lie under an allowed root (symlinks resolved, so `..` and
        link escapes are caught). 400 for malformed input, 403 outside the roots, 404 if must_exist and missing."""
        if not isinstance(raw, str) or not raw or "\0" in raw:
            raise ApiError(400, "bad_path", "empty or malformed path")
        if not raw.startswith("/"):
            raise ApiError(400, "bad_path", "path must be absolute")
        if ".." in Path(raw).parts:
            raise ApiError(403, "path_not_allowed", "path traversal")
        real = Path(os.path.realpath(raw))
        if not any(real == r or real.is_relative_to(r) for r in self.allowed_roots()):
            raise ApiError(403, "path_not_allowed", "path is outside the allowed locations")
        if must_exist and not real.exists():
            raise ApiError(404, "not_found", "no such path")
        return real

    def job(self, jid: str, need_doc: bool = True) -> JobPaths:
        if not JID_RE.match(jid):
            raise ApiError(404, "no_such_job", jid)
        jp = JobPaths.for_id(jid, self.work)
        if not jp.job_json.exists():
            raise ApiError(404, "no_such_job", jid)
        return jp


def get_ctx(request: Request) -> Ctx:
    return request.app.state.ctx


def new_token() -> str:
    return secrets.token_urlsafe(24)
