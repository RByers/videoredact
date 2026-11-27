#!/usr/bin/env python3
"""Mock of the CONTRACTS.md section 9 REST API for developing / testing the web app without WS-SERVER.

  PYTHONPATH=<repo> <root>/.venv/bin/python tests/web/mock_server.py --work WORK [--port 8720]

WORK holds the fixture jobs: `make_fixture_job.py WORK --render` and `... WORK --manual` (see CONTRACTS.md 11). Serves
videoredact/web/static plus the REST + SSE endpoints, in memory: plan ops go through common.plan.apply_ops (so undo is
exact), batches created from the setup screen spawn simulated jobs (stage progress over a few seconds, clones of a
fixture job's data) so the queue / review / render / verify / export flows can be exercised. NOT the real server: no
auth, no worker, frames come from ffmpeg on the proxy. Env MOCK_SPEED=2 runs the simulation twice as fast.
Keep this strictly contract-shaped: the real server must be a drop-in replacement.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import gzip
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from videoredact.common import plan as P  # noqa: E402
from videoredact.common.eta import default_calibration, estimate_cost  # noqa: E402
from videoredact.common.licenses import load as load_licenses  # noqa: E402
from videoredact.common.presets import presets_public  # noqa: E402
from videoredact.contracts.models import (OVERNIGHT_STAGES, STAGE_DEPS, STAGES, FileProbe, Settings,  # noqa: E402
                                          StageState, derive_status)

STATIC = REPO / "videoredact" / "web" / "static"
SPEED = float(os.environ.get("MOCK_SPEED", "1"))
STAGE_SECONDS = {"ingest": 4, "motion": 3, "detect": 8, "track": 2, "plan": 1.5, "render": 6, "verify": 5, "export": 3}
CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; "
       "frame-ancestors 'none'")
FFMPEG = str(Path(os.environ.get("VIDEOREDACT_ROOT", "/Users/rbagent/code/videoredact")) / "vendor/bin/ffmpeg")
LOCK = threading.RLock()


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Mock:
    def __init__(self, work: Path):
        self.work = work
        self.jobs: dict[str, dict] = {}
        self.batches: dict[str, dict] = {}
        self.clients: list[queue.Queue] = []
        self.templates: dict[str, Path] = {}
        self.history: list = []
        for jd in sorted((work / "jobs").glob("j_*")):
            self.load_job_dir(jd)
        for bf in sorted((work / "batches").glob("b_*.json")):
            b = json.loads(bf.read_text())
            self.batches[b["id"]] = b

    # ------------------------------------------------------------------ fixtures
    def load_job_dir(self, jd: Path):
        job = json.loads((jd / "job.json").read_text())
        self.templates[job["id"]] = jd
        self.jobs[job["id"]] = self.make_state(job, jd)

    def make_state(self, job: dict, src_dir: Path, manual: bool = False) -> dict:
        plan = json.loads((src_dir / "plan.json").read_text())
        rs = {"visited": {}, "resolved": {}}
        return {"job": job, "dir": src_dir, "plan": plan, "undo": [], "redo": [], "review_state": rs,
                "progress": None, "report": self.load_report(src_dir), "export": None,
                "has_motion": (src_dir / "motion.json").exists()}

    @staticmethod
    def load_report(d: Path):
        p = d / "verify" / "report.json"
        return json.loads(p.read_text()) if p.exists() else None

    # ------------------------------------------------------------------ views
    def jobs_in_batch(self, bid):
        return [s for s in self.jobs.values() if s["job"].get("batch_id") == bid]

    def summary(self, st: dict) -> dict:
        job = st["job"]
        ix = json.loads((st["dir"] / "index.json").read_text())
        stages = job["stages"]
        vp = st["report"]["status"] == "pass" if st["report"] else None
        eta, fin = self.job_eta(st)
        return {"id": job["id"], "batch_id": job.get("batch_id"), "label": job["label"],
                "status": derive_status({k: StageState(**v) for k, v in stages.items()},
                                        verify_pass=(vp and self.report_current(st))),
                "stages": stages, "duration_s": ix["duration_s"], "n_frames": ix["n_frames"],
                "eta_s": eta, "finish_at": fin, "plan_rev": st["plan"]["rev"],
                "verify_status": st["report"]["status"] if st["report"] else None}

    def job_eta(self, st):
        rem = 0.0
        queued = False
        for s, v in st["job"]["stages"].items():
            if v["state"] == "running":
                rem += (1 - v["fraction"]) * STAGE_SECONDS[s] / SPEED
                queued = True
            elif v["state"] == "queued":
                rem += STAGE_SECONDS[s] / SPEED
                queued = True
        if not queued:
            return None, None
        return round(rem, 1), (dt.datetime.now().astimezone() + dt.timedelta(seconds=rem)).isoformat(timespec="seconds")

    def batch_summary(self, b: dict) -> dict:
        jobs = [self.summary(s) for s in self.jobs_in_batch(b["id"])]
        etas = [j["eta_s"] for j in jobs if j["eta_s"]]
        eta = round(sum(etas), 1) if etas else None
        state = b.get("state", "running")
        if state == "running" and all(all(j["stages"][s]["state"] in ("done", "skipped", "failed", "cancelled")
                                          for s in OVERNIGHT_STAGES) for j in jobs):
            state = b["state"] = "done"
        return {"id": b["id"], "name": b["name"], "created": b["created"], "state": state, "settings": b["settings"],
                "jobs": jobs, "estimate": b.get("estimate"), "eta_s": eta,
                "finish_at": (dt.datetime.now().astimezone() + dt.timedelta(seconds=eta)).isoformat(timespec="seconds")
                if eta else None}

    def worker(self):
        cur = None
        for st in self.jobs.values():
            for s, v in st["job"]["stages"].items():
                if v["state"] == "running":
                    cur = {"job_id": st["job"]["id"], "stage": s}
        return {"alive": True, "pid": os.getpid(), "heartbeat": now(), "current": cur}

    def report_current(self, st) -> bool:
        r = st["report"]
        return bool(r) and r["plan_rev"] == st["plan"]["rev"] and r.get("render_ok", True)

    # ------------------------------------------------------------------ events
    def emit(self, kind: str, data):
        msg = f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode()
        for q in list(self.clients):
            q.put(msg)

    def emit_job(self, st):
        self.emit("job", self.summary(st))

    # ------------------------------------------------------------------ simulation
    def create_batch(self, req: dict) -> dict:
        settings = Settings.model_validate(req["settings"]).model_dump(mode="json", by_alias=True)
        bid = "b_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
        manual = not settings["detect"]["enabled"]
        jids = []
        for path in req["paths"]:
            jid = "j_" + uuid.uuid4().hex[:10]
            tmpl = self.templates["j_manual0001" if manual else "j_fixture0001"]
            tj = json.loads((tmpl / "job.json").read_text())
            stages = {s: StageState().model_dump(mode="json") for s in STAGES}
            for s in STAGES:
                if (s in ("detect", "track") and not settings["detect"]["enabled"]) or \
                        (s == "motion" and not settings["motion"]["enabled"]):
                    stages[s]["state"] = "skipped"
                elif s in OVERNIGHT_STAGES and req.get("start", True):
                    stages[s]["state"] = "queued"
                    stages[s]["queued_at"] = now()
            job = {**tj, "id": jid, "batch_id": bid, "created": now(), "label": Path(path).name,
                   "settings": settings, "stages": stages, "status": "queued"}
            job["source"] = {**tj["source"], "name": Path(path).name, "path": path}
            st = self.make_state(job, tmpl)
            st["has_motion"] = settings["motion"]["enabled"]
            if not manual and not settings["motion"]["enabled"]:
                st["plan"]["objects"] = [o for o in st["plan"]["objects"] if o["follow"] != "scene"]
            st["ready"] = False
            st["report"] = None
            self.jobs[jid] = st
            jids.append(jid)
        est = self.estimate({"paths": req["paths"], "settings": settings})
        b = {"id": bid, "name": req.get("name") or "Batch " + bid[-4:], "created": now(), "settings": settings,
             "jobs": jids, "state": "running", "estimate": est}
        self.batches[bid] = b
        self.emit("batch", self.batch_summary(b))
        return b

    def tick(self, dt_s: float):
        with LOCK:
            running = None
            for st in self.jobs.values():
                for s, v in st["job"]["stages"].items():
                    if v["state"] == "running":
                        running = (st, s)
            if running is None:
                cands = []
                for st in self.jobs.values():
                    for s, v in st["job"]["stages"].items():
                        if v["state"] == "queued" and all(st["job"]["stages"][d]["state"] in ("done", "skipped")
                                                          for d in self.deps_closure(s)):
                            cands.append((-v.get("priority", 0), v["queued_at"] or "", st["job"]["created"], s, st))
                if not cands:
                    return
                cands.sort(key=lambda c: c[:3])
                st, s = cands[0][4], cands[0][3]
                v = st["job"]["stages"][s]
                v.update(state="running", started=now(), fraction=0.0, attempts=v["attempts"] + 1, worker_pid=os.getpid(),
                         msg="starting")
                (st["dir"] / "tmp").mkdir(exist_ok=True)
                self.emit_job(st)
                return
            st, s = running
            v = st["job"]["stages"][s]
            if st.get("cancel"):
                st["cancel"] = False
                v["state"] = "cancelled"
                self.emit_job(st)
                return
            total = STAGE_SECONDS[s] / SPEED
            v["fraction"] = min(1.0, v["fraction"] + dt_s / total)
            frames = st["plan"]["video"]["n_frames"]
            v["msg"] = f"{int(v['fraction'] * frames)}/{frames} frames"
            if st["job"]["settings"].get("_fail") == s:
                v.update(state="failed", error="simulated failure")
                self.emit_job(st)
                return
            eta, _ = self.job_eta(st)
            self.emit("progress", {"schema": "videoredact.progress/1", "job_id": st["job"]["id"], "stage": s,
                                   "state": "running", "done": v["fraction"] * frames, "total": frames,
                                   "fraction": v["fraction"], "msg": v["msg"], "rate": frames / total,
                                   "eta_s": round((1 - v["fraction"]) * total, 1), "job_eta_s": eta, "updated": now()})
            if v["fraction"] >= 1.0:
                self.finish_stage(st, s)

    @staticmethod
    def deps_closure(stage):
        out, todo = set(), list(STAGE_DEPS[stage])
        while todo:
            d = todo.pop()
            if d not in out:
                out.add(d)
                todo += STAGE_DEPS[d]
        return out

    def finish_stage(self, st, s):
        v = st["job"]["stages"][s]
        v.update(state="done", finished=now(), elapsed_s=round(STAGE_SECONDS[s] / SPEED, 1), fraction=1.0, msg="")
        if s == "plan":
            st["ready"] = True
        if s == "render":
            st["rendered_rev"] = st["plan"]["rev"]
        if s == "verify":
            st["report"] = self.make_report(st)
        if s == "export":
            st["export"] = {"dest_dir": v["args"].get("dest_dir"), "dest_name": v["args"].get("name"), "at": now()}
        (st["dir"] / "logs").mkdir(exist_ok=True)
        self.emit_job(st)
        self.emit("batch", self.batch_summary(self.batches[st["job"]["batch_id"]])) if st["job"].get("batch_id") in self.batches else None

    def make_report(self, st) -> dict:
        """Simulated verify: any review 'candidate' item whose centre is not covered by a final box is a residual."""
        plan = st["plan"]
        res = []
        ctx = P.motion_context(self.motion_doc(st))
        for it in self.review_items(st):
            if it["kind"] == "candidate" and it.get("box"):
                n = (it["n0"] + it["n1"]) // 2
                bx = it["box"]
                cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
                cov = any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in P.materialise(plan, n, ctx))
                if not cov:
                    res.append({"n": n, "box": bx, "score": 0.31, "covered": 0.0})
        base = st["report"] or self.load_report(self.templates["j_fixture0001"]) or {}
        checks = [{"id": c, "status": "pass", "detail": "mock", "frames": []} for c in
                  ("frames", "pts", "coverage", "pixelate", "fidelity", "container", "metadata", "bytescan", "audio", "redetect")]
        if res:
            for c in checks:
                if c["id"] == "redetect":
                    c.update(status="fail", detail=f"{len(res)} residual detection(s) in redacted output", frames=[r["n"] for r in res])
        return {"schema": "videoredact.verify/1", "status": "fail" if res else "pass", "created": now(),
                "render_sha256": "mock" + uuid.uuid4().hex[:8], "plan_rev": plan["rev"],
                "plan_sha256": P and "mock", "checks": checks, "residuals": res,
                "validator": {"model": "yunet-mock", "threshold": 0.3, "independent": True}, "incremental": False}

    def motion_doc(self, st):
        if not st["has_motion"]:
            return None
        p = st["dir"] / "motion.json"
        return json.loads(p.read_text()) if p.exists() else None

    def review_items(self, st) -> list[dict]:
        base = json.loads((st["dir"] / "review.json").read_text())["items"] if (st["dir"] / "review.json").exists() else []
        out = list(base)
        if st["report"] and self.report_current(st):
            for i, r in enumerate(st["report"].get("residuals", [])):
                out.append({"id": f"res{i}", "prio": "P0", "kind": "residual", "obj": None, "n0": r["n"], "n1": r["n"],
                            "box": r["box"], "note": f"validator residual, score {r['score']:.2f}, covered {r['covered']:.0%}"})
        rs = st["review_state"]
        for it in out:
            it["visited"] = it["id"] in rs["visited"]
            it["resolution"] = rs["resolved"].get(it["id"], {}).get("resolution")
        out.sort(key=lambda it: (it["prio"], it["n0"]))
        return out

    def estimate(self, req: dict) -> dict:
        settings = Settings.model_validate(req["settings"])
        probes = [FileProbe(**probe_one(p)) for p in req["paths"]]
        start = None
        if req.get("start_at"):
            start = dt.datetime.fromisoformat(req["start_at"])
        else:
            rem = 0.0
            for st in self.jobs.values():
                e, _ = self.job_eta(st)
                rem += e or 0.0
            start = dt.datetime.now().astimezone() + dt.timedelta(seconds=rem)
        return estimate_cost(probes, settings, OVERNIGHT_STAGES, start, default_calibration()).model_dump(mode="json", by_alias=True)


FAKES = {  # fake "thumb drive" files so the setup screen has something to estimate
    "DCIM/100GOPRO/GX010101.MP4": dict(size=2_900_000_000, duration_s=612.0, fps=29.97, width=3840, height=2160, codec="hevc"),
    "DCIM/100GOPRO/GX010102.MP4": dict(size=1_200_000_000, duration_s=245.5, fps=59.94, width=1920, height=1080, codec="h264"),
    "Interviews/interview_long.mov": dict(size=9_400_000_000, duration_s=3300.0, fps=25.0, width=1920, height=1080, codec="h264"),
    "Interviews/broken_file.mp4": None,
}


def probe_one(path: str) -> dict:
    rel = path.split("/stick/", 1)[-1]
    if path.endswith("fixture_clip.mp4"):
        return dict(path=path, ok=True, size=125580, duration_s=3.0, fps=30.0, n_frames=90, width=640, height=360,
                    rotation=0, codec="h264", has_audio=True)
    f = FAKES.get(rel)
    if f is None:
        return dict(path=path, ok=False, error="ffprobe: invalid data found when processing input")
    return dict(path=path, ok=True, n_frames=round(f["duration_s"] * f["fps"]), rotation=0, has_audio=True, **f)


M: Mock


# ====================================================================================================== HTTP
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "mock/0"

    def log_message(self, fmt, *args):
        if os.environ.get("MOCK_LOG"):
            sys.stderr.write("%s %s\n" % (self.command, self.path))

    # --- helpers
    def send_bytes(self, code, body: bytes, ctype="application/json", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def j(self, obj, code=200, headers=None):
        self.send_bytes(code, json.dumps(obj).encode(), headers=headers)

    def err(self, code, error, detail=""):
        self.j({"error": error, "detail": detail}, code)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def file_range(self, path: Path, ctype):
        size = path.stat().st_size
        rng = self.headers.get("Range")
        start, end, code = 0, size - 1, 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                code = 206
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_HEAD = lambda self: self.do_GET()  # noqa: E731

    # --- routing
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        p = unquote(u.path)
        try:
            self.route_get(p, q)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self.err(500, "internal", repr(e))

    def do_POST(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        try:
            self.route_post(unquote(u.path), q, self.body())
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self.err(500, "internal", repr(e))

    def do_DELETE(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        m = re.fullmatch(r"/api/jobs/([^/]+)", unquote(u.path))
        with LOCK:
            if m and m.group(1) in M.jobs and q.get("confirm") == m.group(1):
                del M.jobs[m.group(1)]
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.err(404, "not_found")

    def job(self, jid):
        st = M.jobs.get(jid)
        if not st:
            self.err(404, "not_found", jid)
        return st

    def route_get(self, p, q):
        if p in ("/", "/index.html"):
            return self.send_bytes(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        if p.startswith("/static/"):
            f = (STATIC / p[len("/static/"):]).resolve()
            if STATIC.resolve() not in f.parents or not f.is_file():
                return self.err(404, "not_found")
            ct = {".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8",
                  ".svg": "image/svg+xml", ".json": "application/json"}.get(f.suffix, "application/octet-stream")
            return self.send_bytes(200, f.read_bytes(), ct)
        if p == "/api/health":
            return self.j({"ok": True, "version": "mock", "noncommercial": True, "worker": M.worker()})
        if p == "/api/licenses":
            return self.j(load_licenses())
        if p == "/api/presets":
            return self.j(presets_public())
        if p == "/api/hygiene":
            return self.j({"checks": [{"id": "time_machine", "status": "warn",
                                        "detail": "mock: work root is not excluded from Time Machine"}]})
        if p == "/api/volumes":
            return self.j([{"path": str(M.work / "stick"), "name": "MOCKSTICK", "total_bytes": 64_000_000_000,
                            "free_bytes": 21_000_000_000, "writable": True, "removable": True},
                           {"path": str(M.work), "name": "work root (internal)", "total_bytes": 500_000_000_000,
                            "free_bytes": 211_000_000_000, "writable": True, "removable": False}])
        if p == "/api/files":
            root = Path(q.get("root", ""))
            out = []
            if root.is_dir():
                for f in sorted(root.rglob("*")):
                    if f.is_file() and not f.name.startswith((".", "._")):
                        out.append({"path": str(f), "rel": str(f.relative_to(root)), "size": f.stat().st_size,
                                    "mtime": f.stat().st_mtime, "video": f.suffix.lower() in (".mp4", ".mov", ".m4v", ".mkv")})
                if root == M.work / "stick":
                    for rel in FAKES:
                        out.append({"path": str(root / rel), "rel": rel, "size": (FAKES[rel] or {"size": 1000})["size"],
                                    "mtime": time.time() - 86400, "video": True})
                    out.append({"path": str(root / "notes.txt"), "rel": "notes.txt", "size": 120, "mtime": time.time(), "video": False})
            return self.j(out)
        if p == "/api/calibration":
            return self.j(default_calibration().model_dump(mode="json", by_alias=True))
        if p == "/api/batches":
            with LOCK:
                return self.j(sorted((M.batch_summary(b) for b in M.batches.values()), key=lambda b: b["created"], reverse=True))
        m = re.fullmatch(r"/api/batches/([^/]+)", p)
        if m:
            b = M.batches.get(m.group(1))
            return self.j(M.batch_summary(b)) if b else self.err(404, "not_found")
        if p == "/api/jobs":
            with LOCK:
                js = [M.summary(s) for s in M.jobs.values() if not q.get("batch") or s["job"].get("batch_id") == q["batch"]]
                if q.get("status"):
                    js = [j for j in js if j["status"] == q["status"]]
                return self.j(js)
        if p == "/api/events":
            return self.sse()
        if p == "/api/progress":
            with LOCK:
                return self.j({"jobs": [M.summary(s) for s in M.jobs.values()], "progress": [], "worker": M.worker()})
        m = re.fullmatch(r"/api/jobs/([^/]+)(?:/(.*))?", p)
        if not m:
            return self.err(404, "not_found", p)
        jid, rest = m.group(1), m.group(2) or ""
        with LOCK:
            st = self.job(jid)
            if st is None:
                return
            d = st["dir"]
            if rest == "":
                ix = json.loads((d / "index.json").read_text())
                return self.j({"job": st["job"], "summary": M.summary(st), "index": ix, "progress": None})
            if rest == "index":
                return self.send_bytes(200, (d / "index.json").read_bytes())
            if rest in ("proxy.mp4", "render.mp4"):
                f = d / ("proxy.mp4" if rest == "proxy.mp4" else "render/out.mp4")
                return self.file_range(f, "video/mp4") if f.exists() else self.err(404, "not_found")
            if rest == "motion":
                return self.send_bytes(200, (d / "motion.json").read_bytes()) if st["has_motion"] and (d / "motion.json").exists() \
                    else self.err(404, "no_motion")
            if rest == "plan":
                if st.get("ready") is False:
                    return self.err(404, "not_ready")
                return self.j(st["plan"], headers={"ETag": f'"rev-{st["plan"]["rev"]}"'})
            if rest == "detections":
                return self.j(self.detections(st, q))
            m2 = re.fullmatch(r"frame/(\d+)\.png", rest)
            if m2:
                return self.frame(st, int(m2.group(1)), q)
            m2 = re.fullmatch(r"thumb/([^/]+)\.jpg", rest)
            if m2:
                return self.thumb(st, m2.group(1), q)
            if rest == "review":
                return self.j({"items": M.review_items(st)})
            if rest == "verify":
                if not st["report"]:
                    return self.err(404, "no_verify")
                return self.j(st["report"], headers={"X-Verify-Current": "1" if M.report_current(st) else "0"})
            m2 = re.fullmatch(r"log/([a-z]+)", rest)
            if m2:
                s = m2.group(1)
                v = st["job"]["stages"].get(s, {})
                lines = [f"{now()} INFO {s}: state={v.get('state')} attempts={v.get('attempts')}"]
                if v.get("error"):
                    lines.append(f"{now()} ERROR {s}: {v['error']}")
                    lines.append("Traceback (most recent call last):\n  mock traceback line")
                if v.get("state") == "skipped":
                    lines = [f"{now()} INFO {s}: skipped by settings"]
                return self.send_bytes(200, ("\n".join(lines) + "\n").encode(), "text/plain; charset=utf-8")
            if rest == "audit":
                return self.j({"ok": True, "bad_seq": None, "entries": []})
        self.err(404, "not_found", p)

    def route_post(self, p, q, b):
        if p == "/api/probe":
            return self.j([probe_one(x) for x in b["paths"]])
        if p == "/api/estimate":
            with LOCK:
                return self.j(M.estimate(b))
        if p == "/api/calibration/run":
            return self.j({"started": True}, 202)
        if p == "/api/batches":
            with LOCK:
                nb = M.create_batch(b)
                return self.j(M.batch_summary(nb), 201)
        m = re.fullmatch(r"/api/batches/([^/]+)/cancel", p)
        if m:
            with LOCK:
                bb = M.batches.get(m.group(1))
                if not bb:
                    return self.err(404, "not_found")
                for st in M.jobs_in_batch(bb["id"]):
                    self.cancel(st)
                bb["state"] = "cancelled"
                return self.j(M.batch_summary(bb))
        m = re.fullmatch(r"/api/jobs/([^/]+)/(.+)", p)
        if not m:
            return self.err(404, "not_found", p)
        jid, rest = m.groups()
        with LOCK:
            st = self.job(jid)
            if st is None:
                return
            if rest == "run":
                return self.run_stages(st, b)
            if rest == "cancel":
                self.cancel(st)
                return self.j(M.summary(st))
            if rest == "retry":
                stage = b.get("stage") or next((s for s in STAGES if st["job"]["stages"][s]["state"] in ("failed", "cancelled")), None)
                if stage:
                    hit = False
                    for s in STAGES:
                        v = st["job"]["stages"][s]
                        if s == stage:
                            hit = True
                        if hit and v["state"] in ("failed", "cancelled", "stale", "done", "pending"):
                            v.update(state="queued", queued_at=now(), error=None, fraction=0.0)
                    st["job"]["settings"].pop("_fail", None)
                M.emit_job(st)
                return self.j(M.summary(st))
            if rest == "plan/ops":
                return self.ops(st, b)
            if rest in ("plan/undo", "plan/redo"):
                return self.undo(st, b, rest.endswith("undo"))
            if rest == "follow-scene":
                return self.follow(st, b, "scene")
            if rest == "follow-object":
                return self.follow(st, b, "object")
            if rest == "review/visit":
                rs = st["review_state"]
                rs["visited"][b["item_id"]] = now()
                if b.get("resolution"):
                    rs["resolved"][b["item_id"]] = {"resolution": b["resolution"], "reason": b.get("reason", "")}
                return self.j({"ok": True})
            if rest == "export":
                r = st["report"]
                ok = r and (r["status"] == "pass" or (r["status"] == "fail" and b.get("override_verify")))
                if not (ok and M.report_current(st)):
                    return self.err(409, "gate", "verify is not passing / not current for the current plan")
                dest = b["dest_dir"]
                v = st["job"]["stages"]["export"]
                v.update(state="queued", queued_at=now(), priority=10, args={"dest_dir": dest, "name": b.get("name") or "redacted_" + jid,
                                                                             "include_report": b.get("include_report", False),
                                                                             "override_verify": b.get("override_verify", False)})
                M.emit_job(st)
                return self.j(M.summary(st))
        self.err(404, "not_found", p)

    # --- job actions
    def cancel(self, st):
        for s, v in st["job"]["stages"].items():
            if v["state"] == "queued":
                v["state"] = "cancelled"
            if v["state"] == "running":
                st["cancel"] = True
        M.emit_job(st)

    def run_stages(self, st, b):
        stages = b["stages"]
        sj = st["job"]["stages"]
        for s in stages:
            if s not in sj:
                return self.err(422, "bad_stage", s)
        for s in stages:
            for d in M.deps_closure(s):
                if d not in stages and sj[d]["state"] not in ("done", "skipped"):
                    return self.err(409, "deps_not_done", d)
        for s in stages:
            if sj[s]["state"] in ("running",):
                return self.err(409, "busy", s)
        for s in STAGES:
            if s in stages:
                sj[s].update(state="queued", priority=10, queued_at=now(), error=None, fraction=0.0)
        M.emit_job(st)
        return self.j(M.summary(st))

    def ops(self, st, b):
        plan = st["plan"]
        if b["base_rev"] != plan["rev"]:
            return self.err(409, "stale_rev", str(plan["rev"]))
        try:
            new, inv, changed = P.apply_ops(plan, b["ops"])
        except (P.OpError, KeyError, TypeError, ValueError) as e:
            return self.err(422, "bad_ops", str(e))
        new["rev"] = plan["rev"] + 1
        st["undo"].append((inv, plan["rev"]))
        st["redo"].clear()
        st["plan"] = new
        self.stale(st)
        return self.j({"rev": new["rev"], "plan_sha256": "mock", "changed": changed, "can_undo": True, "can_redo": False})

    def undo(self, st, b, is_undo):
        plan = st["plan"]
        if b["base_rev"] != plan["rev"]:
            return self.err(409, "stale_rev", str(plan["rev"]))
        src, dst = (st["undo"], st["redo"]) if is_undo else (st["redo"], st["undo"])
        if not src:
            return self.err(409, "nothing_to_undo" if is_undo else "nothing_to_redo")
        inv, _ = src.pop()
        new, inv2, changed = P.apply_ops(plan, inv)
        new["rev"] = plan["rev"] + 1
        dst.append((inv2, plan["rev"]))
        st["plan"] = new
        self.stale(st)
        return self.j({"rev": new["rev"], "plan_sha256": "mock", "changed": changed, "can_undo": bool(st["undo"]),
                       "can_redo": bool(st["redo"])})

    def stale(self, st):
        for s in ("render", "verify", "export"):
            v = st["job"]["stages"][s]
            if v["state"] == "done":
                v["state"] = "stale"
        M.emit_job(st)

    def follow(self, st, b, kind):
        plan = st["plan"]
        ks = [int(o["id"][1:]) for o in plan["objects"] if re.fullmatch(r"m\d+", o["id"])]
        oid = f"m{max(ks, default=0) + 1}"
        n, box = b["n"], b["box"]
        nf = plan["video"]["n_frames"]
        if kind == "scene":
            if not st["has_motion"]:
                return self.err(409, "no_motion")
            mo = M.motion_doc(st)
            s0, s1 = P.shot_bounds(n, nf, mo.get("cuts", []))
            n0 = b.get("n0") if b.get("n0") is not None else s0
            n1 = b.get("n1") if b.get("n1") is not None else s1
            obj = {"id": oid, "cls": b.get("cls", "region"), "origin": "follow_scene", "enabled": True, "style": b.get("style"),
                   "keys": [[n, *box, "manual", 0.0]], "span": [n0, n1], "follow": "scene", "flags": [], "label": "", "track": None}
            return self.j({"object": obj, "lost": [], "stopped": {}})
        # follow-object: fake tracker, box drifts +1 px/frame in x, loses at +25 frames
        d = b.get("direction", "both")
        keys = [[n, *box, "manual", 0.0]]
        fw = bw = None
        if d in ("both", "forward"):
            last = min(nf - 1, n + 25)
            for k in range(n + 5, last + 1, 5):
                keys.append([k, box[0] + (k - n), box[1], box[2] + (k - n), box[3], "prop", 0.0])
            fw = "lost" if last < nf - 1 else "end"
        if d in ("both", "backward"):
            first = max(0, n - 10)
            for k in range(n - 5, first - 1, -5):
                keys.insert(0, [k, box[0] + (k - n), box[1], box[2] + (k - n), box[3], "prop", 0.0])
            bw = "cut" if first > 0 else "end"
        keys.sort(key=lambda k: k[0])
        obj = {"id": oid, "cls": b.get("cls", "face"), "origin": "follow_object", "enabled": True, "style": None, "keys": keys,
               "span": None, "follow": "object", "flags": [], "label": "", "track": None}
        stopped = {k: v for k, v in (("forward", fw), ("backward", bw)) if v}
        return self.j({"object": obj, "lost": [keys[-1][0]] if fw == "lost" else [], "stopped": stopped})

    # --- media helpers
    def ffmpeg_png(self, path, n, extra_vf=None, fmt="png"):
        vf = f"select=eq(n\\,{n})" + ("," + extra_vf if extra_vf else "")
        cmd = [FFMPEG, "-v", "error", "-i", str(path), "-vf", vf, "-frames:v", "1", "-f", "image2pipe",
               "-vcodec", "png" if fmt == "png" else "mjpeg", "-"]
        return subprocess.run(cmd, capture_output=True, timeout=30).stdout

    def frame(self, st, n, q):
        d = st["dir"]
        src = d / "render/out.mp4" if (q.get("mode") == "final" and (d / "render/out.mp4").exists()) else d / "proxy.mp4"
        vf = None
        if q.get("crop"):
            x0, y0, x1, y1 = [int(float(v)) for v in q["crop"].split(",")]
            vf = f"crop={x1 - x0}:{y1 - y0}:{x0}:{y0}"
        if q.get("w"):
            vf = (vf + "," if vf else "") + f"scale={int(q['w'])}:-2"
        png = self.ffmpeg_png(src, n, vf)
        if not png:
            return self.err(404, "no_frame")
        self.send_bytes(200, png, "image/png")

    def thumb(self, st, oid, q):
        plan = st["plan"]
        o = next((o for o in plan["objects"] if o["id"] == oid), None)
        if not o:
            return self.err(404, "not_found")
        n = int(q["n"]) if q.get("n") else o["keys"][len(o["keys"]) // 2][0]
        b = P.box_at(o, n, P.motion_context(M.motion_doc(st))) or P.box_at(o, o["keys"][0][0])
        n = n if P.box_at(o, n) else o["keys"][0][0]
        x0, y0, x1, y1 = [int(v) for v in b[:4]]
        pad = 6
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        w, h = max(8, x1 - x0 + pad), max(8, y1 - y0 + pad)
        jpg = self.ffmpeg_png(st["dir"] / "proxy.mp4", n, f"crop={w}:{h}:{x0}:{y0},scale='min(128,iw)':-2", "jpg")
        if not jpg:
            return self.err(404, "no_thumb")
        self.send_bytes(200, jpg, "image/jpeg")

    def detections(self, st, q):
        lo, hi = float(q.get("min", 0.1)), float(q.get("max", 1))
        f0, f1 = int(q.get("from", 0)), int(q.get("to", 10 ** 9))
        frames: dict[str, list] = {}
        for f in (st["dir"] / "detect").glob("*.jsonl.gz") if (st["dir"] / "detect").exists() else []:
            with gzip.open(f, "rt") as fh:
                for line in fh:
                    r = json.loads(line)
                    if f0 <= r["n"] <= f1:
                        ds = [d for d in r["d"] if lo <= d[4] <= hi]
                        if ds:
                            frames.setdefault(str(r["n"]), []).extend(ds)
        return {"frames": frames}

    def sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        qq: queue.Queue = queue.Queue()
        M.clients.append(qq)
        try:
            self.wfile.write(f"event: worker\ndata: {json.dumps(M.worker())}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    msg = qq.get(timeout=15)
                except queue.Empty:
                    msg = b": ping\n\n"
                self.wfile.write(msg)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            M.clients.remove(qq)
            self.close_connection = True


def loop():
    last = time.time()
    while True:
        time.sleep(0.4)
        t = time.time()
        try:
            M.tick(t - last)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
        last = t


def main():
    global M
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--port", type=int, default=8720)
    a = ap.parse_args()
    M = Mock(Path(a.work))
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    print(f"mock server http://127.0.0.1:{a.port}/  (work {a.work})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
