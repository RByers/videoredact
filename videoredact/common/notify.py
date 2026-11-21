"""Change notifications for the file-based state (job.json, progress.json, batches, worker.json, CANCEL flags).

Every atomic state write calls changed(). Inside one process that wakes anything blocked in wait_for() /
wait_change() / wait_change_async() (SSE streams, the idle worker loop, cancel checks, tests) at once instead of
on the next polling tick.

Across processes, over inherited pipes (server.app.spawn_worker sets both up for its worker):
  child -> parent  $VIDEOREDACT_NOTIFY_FD: the child's changed() writes a byte to it; the parent runs pump() on the
                   read end (the worker's progress wakes the server's SSE streams).
  parent -> child  add_peer(fd): the parent's changed() writes a byte to each peer; the child's listen_parent()
                   pumps $VIDEOREDACT_WAKE_FD (a batch queued in the server wakes the idle worker).
Pumped changes are local only (never forwarded again), so pings cannot bounce between processes. Notifications are
hints: readers always re-read the files, so a lost or coalesced byte only costs latency, never correctness."""
from __future__ import annotations

import asyncio
import os
import threading
import time
from typing import Callable, Optional

ENV = "VIDEOREDACT_NOTIFY_FD"
WAKE_ENV = "VIDEOREDACT_WAKE_FD"

_cond = threading.Condition(threading.RLock())     # re-entrant: changed() may run in a signal handler
_gen = 0
_async_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future]] = []
_fd_lock = threading.RLock()
_parent_fd: Optional[int] = None
_parent_env: Optional[str] = None
_peers: set[int] = set()
_listening = False


def generation() -> int:
    return _gen


def changed(forward: bool = True) -> None:
    """Something on disk changed: wake local waiters and (forward=True) ping the parent and child processes."""
    global _gen
    with _cond:
        _gen += 1
        _cond.notify_all()
        waiters = list(_async_waiters)
        _async_waiters.clear()
    for loop, fut in waiters:
        try:
            loop.call_soon_threadsafe(_resolve, fut)
        except RuntimeError:        # loop closed
            pass
    if forward:
        _ping()


def _resolve(fut: asyncio.Future) -> None:
    if not fut.done():
        fut.set_result(None)


def _write(fd: int) -> bool:
    """One ping; False if the reader is gone."""
    try:
        os.write(fd, b".")
    except BlockingIOError:
        pass                        # pipe full: the reader has plenty of unread pings already
    except OSError:
        return False
    return True


def _ping() -> None:
    global _parent_fd, _parent_env
    env = os.environ.get(ENV)
    with _fd_lock:
        if env != _parent_env:
            _parent_env, _parent_fd = env, None
            if env:
                try:
                    fd = int(env)
                    os.set_blocking(fd, False)      # never stall a stage on a slow reader
                    _parent_fd = fd
                except (ValueError, OSError):
                    pass
        if _parent_fd is not None and not _write(_parent_fd):
            _parent_fd = None
        for fd in list(_peers):
            if not _write(fd):
                _peers.discard(fd)


def wait_change(since: int, timeout: Optional[float] = None) -> int:
    """Block until generation() != since (or timeout). Returns the current generation."""
    with _cond:
        _cond.wait_for(lambda: _gen != since, timeout)
        return _gen


def wait_for(pred: Callable[[], bool], timeout: float) -> bool:
    """Block until pred() is true, re-evaluating it only after each change notification. False on timeout."""
    deadline = time.monotonic() + timeout
    while True:
        g = _gen
        if pred():
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        wait_change(g, left)


async def wait_change_async(since: int, timeout: Optional[float] = None) -> int:
    """asyncio flavour of wait_change (SSE streams)."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    with _cond:
        if _gen != since:
            return _gen
        _async_waiters.append((loop, fut))
    try:
        await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        with _cond:
            try:
                _async_waiters.remove((loop, fut))
            except ValueError:
                pass
    return _gen


class Event(threading.Event):
    """threading.Event whose set() is also a change notification (wakes wait_for() callers watching it)."""

    def set(self) -> None:
        super().set()
        changed(forward=False)


def pipe_for_child() -> tuple[int, dict]:
    """(read_fd, env additions) for a child process that should report its changes to us: pass the write end
    (int(env[ENV])) to the child with subprocess pass_fds, close it here after spawning, and pump(read_fd)."""
    r, w = os.pipe()
    return r, {ENV: str(w)}


def add_peer(fd: int) -> None:
    """Ping `fd` (write end of a child's wake pipe) on every local change."""
    os.set_blocking(fd, False)
    with _fd_lock:
        _peers.add(fd)


def remove_peer(fd: int) -> None:
    with _fd_lock:
        _peers.discard(fd)
    try:
        os.close(fd)
    except OSError:
        pass


def pump(read_fd: int, on_eof: Optional[Callable[[], None]] = None) -> threading.Thread:
    """Thread that turns bytes from another process's pipe into local changed() calls; closes the fd at EOF."""
    def run() -> None:
        try:
            while True:
                try:
                    b = os.read(read_fd, 4096)
                except OSError:
                    break
                if not b:
                    break
                changed(forward=False)
        finally:
            try:
                os.close(read_fd)
            except OSError:
                pass
            changed(forward=False)              # the other process exited: its liveness changed
            if on_eof:
                on_eof()
    t = threading.Thread(target=run, daemon=True, name="vr-notify-pump")
    t.start()
    return t


def listen_parent() -> None:
    """In a child: pump the parent's wake pipe ($VIDEOREDACT_WAKE_FD), once per process."""
    global _listening
    env = os.environ.get(WAKE_ENV)
    with _fd_lock:
        if _listening or not env:
            return
        try:
            fd = int(env)
            os.fstat(fd)
        except (ValueError, OSError):
            return
        _listening = True
    pump(fd)
