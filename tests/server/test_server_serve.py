"""The real `serve` process: binds loopback, prints the tokenised URL, supervises the worker, runs a batch with the
fake stages end to end over HTTP, and takes the worker down with it on SIGTERM."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from videoredact.pipeline.queue import pid_alive

REPO = Path(__file__).resolve().parents[2]
PORT = 8713


def call(path, token, body=None, method=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method or ("POST" if body is not None else "GET"),
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-VR-Token": token, "Origin": f"http://127.0.0.1:{PORT}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


def test_serve_end_to_end(work):
    env = {**os.environ, "VIDEOREDACT_WORK": str(work), "VIDEOREDACT_STAGE_PLUGIN": "fakestages",
           "PYTHONPATH": os.pathsep.join([str(REPO), str(REPO / "tests" / "server")]),
           "VIDEOREDACT_NO_CAFFEINATE": "1"}
    p = subprocess.Popen([sys.executable, "-m", "videoredact", "serve", "--no-browser", "--port", str(PORT)],
                         env=env, cwd=REPO, stdout=subprocess.PIPE, text=True)
    worker_pid = None
    try:
        line = p.stdout.readline()
        assert f"http://127.0.0.1:{PORT}/?t=" in line
        token = line.split("?t=")[1].strip()
        t0 = time.time()
        while time.time() - t0 < 20:
            try:
                h = call("/api/health", token)
                if h["worker"]["alive"]:
                    break
            except OSError:
                pass
            time.sleep(0.2)
        assert h["worker"]["alive"]
        worker_pid = h["worker"]["pid"]
        assert worker_pid != p.pid and pid_alive(worker_pid)
        b = call("/api/batches", token, {"paths": [str(work / "stick" / "a.mp4")], "settings": {}})
        t0 = time.time()
        while time.time() - t0 < 30:
            j = call("/api/jobs", token)[0]
            if j["status"] == "review":
                break
            time.sleep(0.3)
        assert j["status"] == "review" and call(f"/api/batches/{b['id']}", token)["state"] == "done"
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=5)
            raise AssertionError("request without token must fail")
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.kill()
    if worker_pid:
        t0 = time.time()
        while pid_alive(worker_pid) and time.time() - t0 < 10:
            time.sleep(0.2)
        assert not pid_alive(worker_pid), "worker must stop with the server"
