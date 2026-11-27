"""FastAPI app factory and `serve` (CONTRACTS 9)."""
from __future__ import annotations

import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from ..common import notify
from ..common.paths import PKG_DIR, REPO_DIR, work_root
from . import routes_job, routes_jobs, routes_review, routes_system
from .core import ApiError, Ctx, new_token
from .security import SecurityMiddleware

STATIC = PKG_DIR / "web" / "static"


def create_app(work: Optional[Path] = None, token: Optional[str] = None, dev: bool = False) -> FastAPI:
    """Return the FastAPI app. token=None generates one; dev=True disables the token check (WS-WEB development
    with the fixture job only; Host/Origin checks stay on). The context is at app.state.ctx (tests tweak
    volumes_root / extra_roots / port there)."""
    work = Path(work) if work else work_root()
    (work / "jobs").mkdir(parents=True, exist_ok=True)
    (work / "batches").mkdir(exist_ok=True)
    ctx = Ctx(work=work, token=token or new_token(), dev=dev)
    app = FastAPI(title="videoredact", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.ctx = ctx

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError):
        return JSONResponse({"error": e.code, "detail": e.detail}, status_code=e.status)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, e: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed", 403: "forbidden", 400: "bad_request"}.get(
            e.status_code, "error")
        return JSONResponse({"error": code, "detail": str(e.detail)}, status_code=e.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        msgs = [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()[:5]]
        return JSONResponse({"error": "validation", "detail": "; ".join(msgs)}, status_code=422)

    @app.exception_handler(NotImplementedError)
    async def _not_impl(_: Request, e: NotImplementedError):
        return JSONResponse({"error": "not_implemented", "detail": str(e)}, status_code=501)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, e: Exception):
        return JSONResponse({"error": "internal", "detail": e.__class__.__name__}, status_code=500)

    for r in (routes_system.router, routes_jobs.router, routes_job.router, routes_review.router):
        app.include_router(r)

    @app.get("/")
    def index():
        p = STATIC / "index.html"
        if not p.is_file():
            raise ApiError(404, "no_ui", "web/static/index.html is missing")
        return FileResponse(p, media_type="text/html")

    if STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.add_middleware(SecurityMiddleware, ctx=ctx)
    return app


# ------------------------------------------------------------------------------------------------ serve
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
VIEWER_GRACE = 10.0     # s with no open viewer tab before serve exits (covers a reload / an EventSource reconnect)


def _chrome_cmd(url: str, profile: Path) -> Optional[list[str]]:
    """The browser binary itself, not `open -na`: with its own --user-data-dir it is a separate Chrome process
    that lives exactly as long as the user's session, so serve can wait on it (and quit it on the way out).
    $VIDEOREDACT_BROWSER: another Chromium-family browser command line (tests: a fake browser)."""
    if os.environ.get("VIDEOREDACT_BROWSER"):
        exe = shlex.split(os.environ["VIDEOREDACT_BROWSER"])
    elif sys.platform == "darwin" and CHROME.exists():
        exe = [str(CHROME)]
    else:
        return None
    return [*exe, f"--user-data-dir={profile}", "--no-first-run", "--disable-sync", "--no-default-browser-check", url]


def spawn_worker(work: Path, on_exit=None) -> subprocess.Popen:
    """Start `videoredact worker` with notify pipes both ways (common.notify): its state writes wake our SSE
    streams at once, our writes (a queued batch) wake it, and its exit calls on_exit."""
    rfd, nenv = notify.pipe_for_child()
    child_w = int(nenv[notify.ENV])
    wake_r, wake_w = os.pipe()
    env = {**os.environ, "VIDEOREDACT_WORK": str(work), "PYTHONUNBUFFERED": "1", **nenv,
           notify.WAKE_ENV: str(wake_r),
           "PYTHONPATH": os.pathsep.join(filter(None, [str(REPO_DIR), os.environ.get("PYTHONPATH", "")]))}
    try:
        with open(work / "worker.log", "ab") as log:
            p = subprocess.Popen([sys.executable, "-m", "videoredact", "worker"], cwd=REPO_DIR, env=env,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                                 pass_fds=(child_w, wake_r))
    except BaseException:
        os.close(rfd)
        os.close(wake_w)
        raise
    finally:
        os.close(child_w)
        os.close(wake_r)
    notify.add_peer(wake_w)

    def exited() -> None:
        p.wait()
        notify.remove_peer(wake_w)
        if on_exit:
            on_exit()
    notify.pump(rfd, exited)
    return p


class WorkerSupervisor(threading.Thread):
    """Keeps one worker process alive ("the server restarts a dead worker")."""

    def __init__(self, work: Path):
        super().__init__(daemon=True, name="vr-supervisor")
        self.work, self.proc, self.halt, self.wake = work, None, threading.Event(), threading.Event()

    def run(self) -> None:
        from ..pipeline import worker_status
        while not self.halt.is_set():
            if self.proc is None or self.proc.poll() is not None:
                if not worker_status(self.work)["alive"]:           # someone else (CLI `worker`) may be running
                    self.proc = spawn_worker(self.work, on_exit=self.wake.set)
            self.wake.wait(5.0)                                     # our worker exiting wakes us at once
            self.wake.clear()

    def begin_stop(self) -> None:
        """Non-blocking: stop respawning and SIGTERM the worker (its running stage is re-queued, not lost)."""
        self.halt.set()
        self.wake.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()

    def kill(self) -> None:
        self.halt.set()
        self.wake.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()

    def stop(self, timeout: float = 10.0) -> None:
        self.begin_stop()
        if self.proc is not None:
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


def serve(port: int = 0, open_browser: bool = True, dev: bool = False, work: Optional[Path] = None,
          start_worker: bool = True) -> None:
    """Bind 127.0.0.1:<port or random>, print the tokenised URL, optionally launch Chrome with a per-session
    profile under <work>/browser, start the worker subprocess. With open_browser, the session ends (as on SIGTERM)
    when that browser exits or its last app tab has been closed for VIEWER_GRACE seconds."""
    import uvicorn
    work = Path(work) if work else work_root()
    app = create_app(work, dev=dev)
    ctx: Ctx = app.state.ctx
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    ctx.port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{ctx.port}/" + ("" if dev else f"?t={ctx.token}")
    print(f"videoredact (NON-COMMERCIAL DEMO) serving on {url}", flush=True)
    sup = WorkerSupervisor(work) if start_worker else None
    if sup:
        sup.start()
    browser: Optional[subprocess.Popen] = None
    if open_browser:
        profile = work / "browser" / f"s_{int(time.time())}"
        profile.mkdir(parents=True, exist_ok=True)
        cmd = _chrome_cmd(url, profile)
        if cmd:
            # own session: a ^C in serve's terminal reaches serve only, which then quits the browser itself
            browser = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        else:
            import webbrowser
            webbrowser.open(url)

    def on_signal() -> None:
        # Runs on the first ^C / SIGTERM: end SSE streams and start the worker's shutdown in parallel with uvicorn's.
        ctx.shutting_down.set()
        notify.changed()                             # wake SSE streams so they see shutting_down
        with ctx.viewers_changed:
            ctx.viewers_changed.notify_all()         # and the viewer watch
        if sup:
            sup.begin_stop()

    def stop_serving(why: str) -> None:
        """Shut down as on SIGTERM, from a watch thread: the launched browser has exited / its tab was closed."""
        if ctx.shutting_down.is_set():
            return
        print(f"{why}: shutting down", flush=True)
        on_signal()
        server.should_exit = True

    def watch_browser() -> None:
        browser.wait()
        stop_serving("browser exited")

    def watch_viewers() -> None:
        """Once a viewer tab has connected, exit when none is left for `grace` seconds."""
        grace = float(os.environ.get("VIDEOREDACT_VIEWER_GRACE") or VIEWER_GRACE)
        cv, done = ctx.viewers_changed, ctx.shutting_down.is_set
        with cv:
            cv.wait_for(lambda: ctx.viewers > 0 or done())
            while not done():
                cv.wait_for(lambda: ctx.viewers == 0 or done())
                if not cv.wait_for(lambda: ctx.viewers > 0 or done(), grace):
                    break
        stop_serving("viewer closed")

    class _Server(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            on_signal()
            super().handle_exit(sig, frame)          # a second ^C here = uvicorn force-exit
            # Handled: don't let uvicorn re-raise it after shutdown (KeyboardInterrupt traceback / SIGTERM death
            # before `finally` runs).
            self._captured_signals.clear()

    # uvicorn restores these handlers once it has shut down. A further ^C while we wait for the worker then means
    # "hurry up": kill the worker rather than abandon it (it runs in its own session, so it never sees our ^C).
    def hurry(*_) -> None:
        if sup:
            sup.kill()
        if not server.started:
            raise KeyboardInterrupt
    # timeout_graceful_shutdown: backstop for long-lived responses (e.g. a video range request) that would
    # otherwise keep uvicorn waiting for connections to close.
    server = _Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off",
                                    timeout_graceful_shutdown=2))
    signal.signal(signal.SIGINT, hurry)
    signal.signal(signal.SIGTERM, hurry)
    if open_browser:                                 # we own the viewer: closing it ends the session
        threading.Thread(target=watch_viewers, daemon=True, name="vr-viewers").start()
        if browser:
            threading.Thread(target=watch_browser, daemon=True, name="vr-browser").start()
    try:
        server.run(sockets=[sock])
    finally:
        if browser and browser.poll() is None:      # its profile is deleted below: quit it first
            browser.terminate()
            try:
                browser.wait(5)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait()
        if sup:
            sup.stop()
        shutil.rmtree(work / "browser", ignore_errors=True)
