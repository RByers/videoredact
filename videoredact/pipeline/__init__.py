"""WS-SERVER: stage orchestration, persistent queue and worker (CONTRACTS.md §3, §7).

run_stage() is the ONE way a stage is executed (CLI, worker, tests). Stage packages are called only through
pipeline.registry (injectable in tests) with the frozen signature. Modules:
  runner    run_stage + job.json bookkeeping       queue     create_batch / enqueue / cancel / retry / recover / claim
  worker    run_worker loop, heartbeat, caffeinate   etasvc    ETA service      docs  cached plan / verify readers
"""
from __future__ import annotations

from . import registry
from .queue import (QueueError, cancel_batch, cancel_job, claim_next, create_batch, enqueue, list_job_docs, recover,
                    refresh_batch, retry, start_batch)
from .runner import all_deps, downstream, fingerprint, run_stage, upd
from .worker import run_worker, worker_status

__all__ = ["registry", "QueueError", "cancel_batch", "cancel_job", "claim_next", "create_batch", "enqueue",
           "list_job_docs", "recover", "refresh_batch", "retry", "start_batch", "all_deps", "downstream",
           "fingerprint", "run_stage", "upd", "run_worker", "worker_status"]
