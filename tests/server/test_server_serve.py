"""The real `serve` process: binds loopback, prints the tokenised URL, supervises the worker, runs a batch with the
fake stages end to end over HTTP, and takes the worker down with it on SIGTERM."""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import urllib.request
from pathlib import Path

from videoredact.pipeline.queue import pid_alive

REPO = Path(__file__).resolve().parents[2]


def call(base, path, token, body=None, method=None):
    req = urllib.request.Request(f"{base}{path}", method=method or ("POST" if body is not None else "GET"),
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-VR-Token": token, "Origin": base,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


def events(base, token):
    """(event, data) pairs from the server's SSE stream, as they arrive (blocking reads, no polling)."""
    req = urllib.request.Request(f"{base}/api/events?for=60", headers={"X-VR-Token": token})
    with urllib.request.urlopen(req, timeout=60) as r:
        ev = data = None
        for raw in r:
            line = raw.decode().rstrip("\n")
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
            elif line == "" and ev:
                yield ev, data
                ev = data = None


def test_serve_end_to_end(work):
    env = {**os.environ, "VIDEOREDACT_WORK": str(work), "VIDEOREDACT_STAGE_PLUGIN": "fakestages",
           "PYTHONPATH": os.pathsep.join([str(REPO), str(REPO / "tests" / "server")]),
           "VIDEOREDACT_NO_CAFFEINATE": "1"}
    p = subprocess.Popen([sys.executable, "-m", "videoredact", "serve", "--no-browser", "--port", "0"],
                         env=env, cwd=REPO, stdout=subprocess.PIPE, text=True)
    worker_pid = None
    try:
        line = p.stdout.readline()
        # port 0: the OS picks a free one, so concurrent runs (other checkouts) can't collide on a fixed port
        m = re.search(r"(http://127\.0\.0\.1:\d+)/\?t=(\S+)", line)
        assert m, line
        base, token = m.groups()
        stream = events(base, token)      # the socket is bound before the URL is printed: connecting can't race
        b = None
        job_status = batch_state = None
        for ev, d in stream:
            if ev == "worker" and d["alive"]:
                worker_pid = d["pid"]
                if b is None:             # queue work once the supervised worker is up
                    b = call(base, "/api/batches", token, {"paths": [str(work / "stick" / "a.mp4")], "settings": {}})
            elif ev == "job":
                job_status = d["status"]
            elif ev == "batch" and b and d["id"] == b["id"]:
                batch_state = d["state"]
            if job_status == "review" and batch_state == "done":
                break
        stream.close()
        assert job_status == "review" and call(base, f"/api/batches/{b['id']}", token)["state"] == "done"
        assert worker_pid != p.pid and pid_alive(worker_pid)
        assert call(base, "/api/health", token)["worker"]["pid"] == worker_pid
        try:
            urllib.request.urlopen(f"{base}/api/health", timeout=5)
            raise AssertionError("request without token must fail")
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.kill()
    assert p.returncode == 0
    # serve waits for (and reaps) its worker before exiting, so it is already gone
    assert worker_pid and not pid_alive(worker_pid), "worker must stop with the server"



def _serve_with_browser(work, mode, grace):
    """serve launching tests/server/fake_browser.py as its "Chrome" (no worker: not what's under test)."""
    env = {**os.environ, "VIDEOREDACT_WORK": str(work), "VIDEOREDACT_NO_CAFFEINATE": "1", "FAKE_BROWSER": mode,
           "VIDEOREDACT_VIEWER_GRACE": str(grace),
           "VIDEOREDACT_BROWSER": shlex.join([sys.executable, str(REPO / "tests" / "server" / "fake_browser.py")])}
    p = subprocess.Popen([sys.executable, "-m", "videoredact", "serve", "--no-worker", "--port", "0"],
                         env=env, cwd=REPO, stdout=subprocess.PIPE, text=True)
    try:
        out = p.communicate(timeout=30)[0]        # blocks until serve exits by itself
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert p.returncode == 0, out
    return out


def test_serve_exits_when_browser_quits(work):
    # grace far beyond the timeout: only the browser process exiting can end serve in time
    out = _serve_with_browser(work, "quit", grace=600)
    assert "browser exited: shutting down" in out
    assert not (work / "browser").exists(), "per-session profile removed"


def test_serve_exits_when_viewer_tab_closed(work):
    # the fake keeps running after closing its tab (Chrome on macOS); serve exits and quits it
    out = _serve_with_browser(work, "close_tab", grace=0.1)
    assert "viewer closed: shutting down" in out
