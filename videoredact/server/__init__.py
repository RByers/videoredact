"""WS-SERVER: FastAPI app on 127.0.0.1 (CONTRACTS.md §9). Serves web/static and the REST + SSE API; spawns the
worker process (python -m videoredact worker) and never runs stages in the HTTP process except the short
interactive calls (frame preview, follow-scene, follow-object)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def create_app(work: Optional[Path] = None, token: Optional[str] = None, dev: bool = False):
    """Return the FastAPI app. token=None generates one; dev=True disables the token check (WS-WEB development
    with the fixture job only)."""
    raise NotImplementedError("WS-SERVER: create_app")


def serve(port: int = 0, open_browser: bool = True, dev: bool = False, work: Optional[Path] = None,
          start_worker: bool = True) -> None:
    """Bind 127.0.0.1:<port or random>, print the tokenised URL, optionally launch Chrome with a per-session
    profile under <work>/browser, start the worker subprocess."""
    raise NotImplementedError("WS-SERVER: serve")
