"""The single worker loop (CONTRACTS 3): recover(), then claim -> run_stage(actor="worker") until stopped.
Writes <work>/worker.json every 5 s; keeps the Mac awake (caffeinate child) only while a stage runs."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from ..common.jsonio import atomic_write_json, read_json
from ..common.log import now_iso
from ..common.progress import Cancelled, FileCancel
from . import runner
from .queue import claim_next, pid_alive, recover, refresh_batch

HEARTBEAT_S = 5.0
ALIVE_WITHIN_S = 20.0


def worker_status(work: Path) -> dict:
    """{alive, pid, heartbeat, current} from worker.json (alive = process exists and heartbeat is fresh)."""
    try:
        w = read_json(work / "worker.json")
    except (OSError, ValueError):
        return {"alive": False, "pid": None, "heartbeat": None, "current": None}
    fresh = False
    try:
        import datetime as dt
        fresh = (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(w["heartbeat"])).total_seconds() \
            < ALIVE_WITHIN_S
    except (KeyError, ValueError, TypeError):
        pass
    alive = bool(pid_alive(w.get("pid")) and fresh)
    return {"alive": alive, "pid": w.get("pid"), "heartbeat": w.get("heartbeat"),
            "current": w.get("current") if alive else None}


class _Awake:
    """`caffeinate -i -s -w <worker pid>` while work is running (released when the queue is idle)."""

    def __init__(self) -> None:
        self.proc: Optional[subprocess.Popen] = None

    def ensure(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        exe = shutil.which("caffeinate")
        if not exe or os.environ.get("VIDEOREDACT_NO_CAFFEINATE"):
            return
        try:
            self.proc = subprocess.Popen([exe, "-i", "-s", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.proc = None

    def release(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None


class _Heartbeat(threading.Thread):
    def __init__(self, work: Path):
        super().__init__(daemon=True, name="vr-heartbeat")
        self.work, self.started, self.current = work, now_iso(), None
        self.halt = threading.Event()

    def beat(self) -> None:
        atomic_write_json(self.work / "worker.json", {"pid": os.getpid(), "started": self.started,
                                                      "heartbeat": now_iso(), "current": self.current}, indent=None)

    def run(self) -> None:
        while not self.halt.wait(HEARTBEAT_S):
            try:
                self.beat()
            except OSError:
                pass


def run_worker(work: Path, drain: bool = False, stop: Optional[threading.Event] = None, poll_s: float = 1.0) -> None:
    """Single worker loop: recover(), then repeatedly claim the highest-priority runnable queued stage (lock
    <work>/queue.lock), run_stage(actor="worker"), write <work>/worker.json heartbeat every 5 s.
    drain=True returns when nothing is runnable (CLI `run`). A second non-drain worker refuses to start while a
    live one exists. SIGTERM/SIGINT (main thread) stop the loop; a running stage is re-queued, not cancelled."""
    work = Path(work)
    stop = stop or threading.Event()
    if not drain and worker_status(work)["alive"] and worker_status(work)["pid"] != os.getpid():
        return
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, lambda *_: stop.set())
            except (ValueError, OSError):
                pass
    recover(work)
    hb = _Heartbeat(work)
    hb.beat()
    hb.start()
    awake = _Awake()
    try:
        while not stop.is_set():
            claimed = claim_next(work, os.getpid())
            if claimed is None:
                awake.release()
                hb.current = None
                hb.beat()
                if drain:
                    break
                stop.wait(poll_s)
                continue
            job, stage = claimed
            awake.ensure()
            hb.current = {"job_id": job.id, "stage": stage}
            hb.beat()
            try:
                from ..common.jobs import load_job
                args = dict(load_job(job).stages[stage].args)
                runner.run_stage(job, stage, actor="worker", cancel=FileCancel(job.cancel_flag, stop), **args)
            except Cancelled:
                pass
            except Exception:  # noqa: BLE001 - run_stage already recorded the failure in job.json + log
                pass
            finally:
                hb.current = None
                if not stop.is_set():
                    job.cancel_flag.unlink(missing_ok=True)
                _refresh(work, job)
                hb.beat()
    finally:
        awake.release()
        hb.halt.set()
        (work / "worker.json").unlink(missing_ok=True)


def _refresh(work: Path, job) -> None:
    try:
        from ..common.jobs import load_job
        bid = load_job(job).batch_id
        if bid and (work / "batches" / f"{bid}.json").exists():
            refresh_batch(work, bid)
    except Exception:  # noqa: BLE001
        pass


def sleep_until(pred, timeout: float, step: float = 0.05) -> bool:
    """Test helper: poll pred() until true or timeout."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())
