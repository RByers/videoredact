"""Queue / worker / state machine (CONTRACTS 3) against fake stages."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import fakestages
from videoredact import pipeline
from videoredact.common.jobs import load_job, update_job
from videoredact.common.log import audit_check
from videoredact.common.paths import JobPaths, batch_path
from videoredact.common.progress import Cancelled
from videoredact.contracts.models import BatchDoc, OVERNIGHT_STAGES, Settings
from videoredact.pipeline import QueueError, queue
from videoredact.common import notify

REPO = Path(__file__).resolve().parents[2]


def states(job):
    return {k: v.state for k, v in load_job(job).stages.items()}


def mk_batch(work, names=("a.mp4",), settings=None, start=True):
    paths = [str(work / "stick" / n) for n in names]
    b = pipeline.create_batch(paths, settings or Settings(), name="t", work=work, start=start)
    return b, [JobPaths.for_id(j, work) for j in b.jobs]


def drain(work):
    pipeline.run_worker(work, drain=True)


def test_create_batch_queues_overnight(work, fake_stages):
    b, (j,) = mk_batch(work)
    assert b.state == "running" and b.started and batch_path(b.id, work).exists()
    d = load_job(j)
    assert d.batch_id == b.id and d.status == "queued"
    assert {k: v.state for k, v in d.stages.items()} == {
        "ingest": "queued", "motion": "queued", "detect": "queued", "track": "queued", "plan": "queued",
        "render": "pending", "verify": "pending", "export": "pending"}
    assert all(d.stages[s].priority == 0 and d.stages[s].queued_at for s in OVERNIGHT_STAGES)


def test_switches_skip_stages(work, fake_stages):
    s = Settings()
    s.detect.enabled = False
    _, (j,) = mk_batch(work, settings=s)
    st = states(j)
    assert (st["detect"], st["track"], st["motion"], st["ingest"], st["plan"]) == \
        ("skipped", "skipped", "queued", "queued", "queued")
    s2 = Settings()
    s2.detect.enabled = s2.motion.enabled = False
    _, (j2,) = mk_batch(work, settings=s2)
    drain(work)
    assert states(j2) == {"ingest": "done", "motion": "skipped", "detect": "skipped", "track": "skipped",
                          "plan": "done", "render": "pending", "verify": "pending", "export": "pending"}
    assert load_job(j2).status == "review"
    assert [c for c in fakestages.CALLS if c[0] == j2.id] == [(j2.id, "ingest"), (j2.id, "plan")]


def test_drain_runs_in_order_and_bookkeeps(work, fake_stages):
    b, (j1, j2) = mk_batch(work, ("a.mp4", "b.mov"))
    drain(work)
    for j in (j1, j2):
        d = load_job(j)
        assert d.status == "review" and all(d.stages[s].state == "done" for s in OVERNIGHT_STAGES)
        assert d.stages["ingest"].elapsed_s is not None and d.stages["plan"].outputs
        ok, bad = audit_check(j.audit)
        assert ok and len(j.audit.read_text().splitlines()) == 5
        assert j.log("detect").exists() and json.loads(j.progress.read_text())["state"] == "done"
        assert not j.cancel_flag.exists()
    # job order: first job's chain finishes before the second starts; deps respected
    seq = [c for c in fakestages.CALLS]
    assert [c[0] for c in seq] == [j1.id] * 5 + [j2.id] * 5
    assert [c[1] for c in seq[:5]][0] == "ingest" and [c[1] for c in seq[:5]][-1] == "plan"
    assert pipeline.refresh_batch(work, b.id).state == "done"
    assert not (work / "worker.json").exists()


def test_run_stage_extends_stale_downstream(work, fake_stages):
    _, (j,) = mk_batch(work)
    drain(work)
    pipeline.enqueue(j, ["render", "verify"], priority=10)
    drain(work)
    assert states(j)["verify"] == "done"
    pipeline.enqueue(j, ["detect"], priority=0)           # re-run upstream
    drain(work)
    st = states(j)
    assert st["detect"] == "done" and st["track"] == "stale" and st["plan"] == "stale" and st["render"] == "stale"


def test_interactive_priority_jumps_queue(work, fake_stages):
    _, (j1, j2) = mk_batch(work, ("a.mp4", "b.mov"))
    # j1 fully done, then render requested while j2 still has everything queued
    for s in OVERNIGHT_STAGES:
        update_job(j1, lambda d, s=s: setattr(d.stages[s], "state", "done"))
    # drop j2's ingest in the middle: run j2 ingest only
    pipeline.enqueue(j1, ["render"], priority=10)
    claim = queue.claim_next(work)
    assert claim[0].id == j1.id and claim[1] == "render"          # beats older priority-0 work


def test_enqueue_rules(work, fake_stages):
    _, (j,) = mk_batch(work)
    with pytest.raises(QueueError) as e:                           # overnight still queued
        pipeline.enqueue(j, ["render"], priority=10)
    assert e.value.kind == "deps_not_done"
    drain(work)
    order = pipeline.enqueue(j, ["export"], priority=10, args={"dest_dir": "/x"})
    assert order == ["render", "verify", "export"]                 # interactive deps are queued automatically
    assert load_job(j).stages["export"].args == {"dest_dir": "/x"}
    assert load_job(j).stages["render"].args == {}
    with pytest.raises(ValueError):
        pipeline.enqueue(j, ["nope"])
    s = Settings()
    s.motion.enabled = False
    _, (j2,) = mk_batch(work, settings=s)
    with pytest.raises(QueueError) as e:
        pipeline.enqueue(j2, ["motion"])
    assert e.value.kind == "stage_skipped"
    update_job(j2, lambda d: setattr(d.stages["detect"], "state", "running"))
    with pytest.raises(QueueError) as e:
        pipeline.enqueue(j2, ["detect"])
    assert e.value.kind == "busy"


def test_failure_blocks_downstream_and_retry(work, fake_stages):
    fakestages.BEHAVIOUR["detect"] = {"fail": "boom"}
    b, (j,) = mk_batch(work)
    drain(work)
    st = states(j)
    assert st["ingest"] == st["motion"] == "done" and st["detect"] == "failed"
    assert st["track"] == st["plan"] == "queued"                   # stuck behind the failed dep
    d = load_job(j)
    assert d.status == "failed" and "boom" in d.stages["detect"].error and d.stages["detect"].attempts == 1
    assert "boom" in j.log("detect").read_text()
    assert audit_check(j.audit)[0] and "detect.failed" in j.audit.read_text()
    assert pipeline.refresh_batch(work, b.id).state == "done"      # terminal (failed) counts as finished
    fakestages.BEHAVIOUR.clear()
    pipeline.retry(j)                                              # default: the failed stage + downstream
    assert states(j)["detect"] == "queued" and load_job(j).status == "processing"
    assert pipeline.refresh_batch(work, b.id).state == "running"
    drain(work)
    assert load_job(j).status == "review" and load_job(j).stages["detect"].attempts == 2
    with pytest.raises(QueueError):
        pipeline.retry(j)                                          # nothing failed/cancelled any more


def test_retry_named_stage_requeues_upstream_cancelled(work, fake_stages):
    _, (j,) = mk_batch(work)
    pipeline.cancel_job(j)
    assert set(states(j).values()) == {"cancelled", "pending"} and load_job(j).status == "cancelled"
    pipeline.retry(j, "plan")                                      # needs the cancelled upstream ones too
    assert all(states(j)[s] == "queued" for s in OVERNIGHT_STAGES)
    drain(work)
    assert load_job(j).status == "review"


def test_cancel_queued_and_running(work, fake_stages):
    b, (j1, j2) = mk_batch(work, ("a.mp4", "b.mov"))
    gate = fakestages.gate("detect")
    t = threading.Thread(target=drain, args=(work,))
    t.start()
    assert notify.wait_for(lambda: states(j1)["detect"] == "running", 10)
    pipeline.cancel_job(j1)
    assert j1.cancel_flag.exists() and states(j1)["track"] == "cancelled" and states(j1)["plan"] == "cancelled"
    assert states(j1)["detect"] == "running"                       # still stopping
    assert notify.wait_for(lambda: states(j1)["detect"] == "cancelled", 10)
    assert notify.wait_for(lambda: not j1.cancel_flag.exists(), 5)
    gate.set()
    t.join(30)
    assert not t.is_alive()
    assert load_job(j1).status == "cancelled" and states(j1)["ingest"] == "done"
    assert load_job(j2).status == "review"                         # other job unaffected, worker moved on
    assert json.loads(j1.progress.read_text())["state"] == "cancelled"
    # batch cancel
    b2, (j3,) = mk_batch(work, ("a.mp4",))
    doc = pipeline.cancel_batch(work, b2.id)
    assert doc.state == "cancelled" and load_job(j3).status == "cancelled"
    pipeline.retry(j3)
    assert pipeline.refresh_batch(work, b2.id).state == "running"


def test_recover_dead_worker(work, fake_stages):
    _, (j,) = mk_batch(work)
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    dead = p.pid
    assert not queue.pid_alive(dead)

    def crash(d):
        d.stages["ingest"].state, d.stages["ingest"].worker_pid = "done", None
        d.stages["motion"].state, d.stages["motion"].worker_pid = "running", dead
        d.stages["detect"].state, d.stages["detect"].worker_pid = "running", os.getpid()    # alive: untouched
    update_job(j, crash)
    assert pipeline.recover(work) == [j.id]
    st = states(j)
    assert st["motion"] == "queued" and st["detect"] == "running"
    assert load_job(j).stages["motion"].msg == "resumed after restart"
    # a CANCEL flag left behind by the dead worker means the stage was being cancelled
    update_job(j, lambda d: (setattr(d.stages["motion"], "state", "running"),
                             setattr(d.stages["motion"], "worker_pid", dead)))
    j.cancel_flag.write_text("x")
    pipeline.recover(work)
    assert states(j)["motion"] == "cancelled" and not j.cancel_flag.exists()


def test_worker_stop_requeues_running_stage(work, fake_stages):
    _, (j,) = mk_batch(work)
    fakestages.gate("motion")
    stop = notify.Event()
    t = threading.Thread(target=pipeline.run_worker, args=(work, False, stop), daemon=True)
    t.start()
    try:
        # claim_next marks the stage running just before the worker records it as `current`: wait for both
        assert notify.wait_for(lambda: states(j)["motion"] == "running" and
                               pipeline.worker_status(work)["current"] == {"job_id": j.id, "stage": "motion"}, 10)
    finally:
        stop.set()
        t.join(15)
    assert not t.is_alive()
    assert states(j)["motion"] == "queued"                         # resumable, not cancelled
    assert load_job(j).stages["motion"].msg.startswith("interrupted")


def test_second_worker_refuses_while_first_alive(work, fake_stages):
    from videoredact.common.jsonio import atomic_write_json
    from videoredact.common.log import now_iso
    other = subprocess.Popen(["cat"], stdin=subprocess.PIPE)        # any live process that is not us
    try:
        atomic_write_json(work / "worker.json", {"pid": other.pid, "started": now_iso(), "heartbeat": now_iso(),
                                                 "current": None})
        assert pipeline.worker_status(work)["alive"]
        t0 = time.monotonic()
        pipeline.run_worker(work, drain=False)                     # returns at once: a live worker exists
        assert time.monotonic() - t0 < 2
        assert (work / "worker.json").exists()                     # ...and did not delete the other's file
    finally:
        other.stdin.close()
        other.wait()
    assert not pipeline.worker_status(work)["alive"]               # dead pid -> not alive


def test_unimplemented_stage_is_recorded_as_failed(work):
    # no overrides: the real stubs raise NotImplementedError (until the other workstreams merge)
    from videoredact.pipeline import registry
    with registry.override(ingest=fakestages.make("ingest"),
                           motion=lambda *a, **k: (_ for _ in ()).throw(NotImplementedError("WS-DETECT"))):
        _, (j,) = mk_batch(work)
        drain(work)
    d = load_job(j)
    assert d.stages["motion"].state == "failed" and "NotImplementedError" in d.stages["motion"].error
    assert d.stages["ingest"].state == "done"


def test_kill9_worker_mid_stage_resumes(work):
    rfd, nenv = notify.pipe_for_child()          # the worker pings this pipe on every state write
    wfd = int(nenv[notify.ENV])
    env = {**os.environ, "VIDEOREDACT_WORK": str(work), "VIDEOREDACT_STAGE_PLUGIN": "fakestages",
           "PYTHONPATH": os.pathsep.join([str(REPO), str(REPO / "tests" / "server")]),
           "FAKE_LOG": str(work / "calls.log"), "FAKE_BEHAVIOUR": json.dumps({"detect": {"hang": True}}),
           "VIDEOREDACT_NO_CAFFEINATE": "1", **nenv}
    _, (j,) = mk_batch(work)
    py = sys.executable
    w1 = subprocess.Popen([py, "-m", "videoredact", "worker"], env=env, cwd=REPO, pass_fds=(wfd,))
    os.close(wfd)
    try:
        def in_detect():           # the fake detect has started (and hangs): its first progress.json is on disk
            try:
                return json.loads(j.progress.read_text())["msg"] == "detect 0"
            except (OSError, ValueError):
                return False
        with os.fdopen(rfd, "rb", buffering=0) as pings:
            while not in_detect():
                assert pings.read(4096), "worker exited before detect started"     # blocks until the next write
        assert load_job(j).stages["detect"].worker_pid == w1.pid
        assert states(j)["ingest"] == "done"
        w1.send_signal(signal.SIGKILL)
        w1.wait(10)
    finally:
        if w1.poll() is None:
            w1.kill()
    assert states(j)["detect"] == "running"                        # crashed mid-stage: state left behind
    env2 = {k: v for k, v in env.items() if k != notify.ENV} | {"FAKE_BEHAVIOUR": "{}"}
    w2 = subprocess.run([py, "-m", "videoredact", "worker", "--drain"], env=env2, cwd=REPO, timeout=120)
    assert w2.returncode == 0
    d = load_job(j)
    assert d.status == "review" and d.stages["detect"].attempts == 2
    calls = (work / "calls.log").read_text().split()
    names = [c for c in calls if ":" in c]
    assert names.count(f"{j.id}:ingest") == 1 and names.count(f"{j.id}:detect") == 2   # only detect re-ran
