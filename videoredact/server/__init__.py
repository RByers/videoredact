"""WS-SERVER: FastAPI app on 127.0.0.1 (CONTRACTS.md §9). Serves web/static and the REST + SSE API; spawns the
worker process (python -m videoredact worker) and never runs stages in the HTTP process except the short
interactive calls (frame preview, follow-scene, follow-object, calibration).

Modules: app (create_app, serve)  security (Host/Origin/token)  core (Ctx, path safety)  routes_system /
routes_jobs / routes_job / routes_review (endpoints)  planops (revision + undo/redo)  views (summaries)."""
from __future__ import annotations

from .app import create_app, serve

__all__ = ["create_app", "serve"]
