"""Stage functions composed from more than one workstream (STAGE_FUNCS points here; pipeline may call them all)."""
from __future__ import annotations

import time

from ..common.jsonio import read_json
from ..common.log import stage_logger
from ..common.paths import JobPaths
from ..common.progress import Cancelled, CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def plan(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress, cancel: CancelToken | None = None,
         force: bool = False) -> StageResult:
    """track.draft_plan, then every object's objects-list thumbnail (render.write_default_thumbs: one sequential
    decode overnight, so review opens without decoding). The thumbnails are only a cache: a failure is logged and
    never fails the stage (the server makes missing ones on demand)."""
    from ..render import write_default_thumbs
    from ..track import draft_plan
    res = draft_plan(job, settings, progress, cancel, force=force)
    log = stage_logger(job, "plan")
    t0 = time.monotonic()
    try:
        n = write_default_thumbs(job, read_json(job.plan)["objects"], progress, cancel)
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        log.warning("thumbnails failed (%s: %s); review will make them on demand", e.__class__.__name__, e)
        n = 0
    else:
        log.info("plan: %d thumbnails in %.1f s", n, time.monotonic() - t0)
    progress(1, 1, "plan done")
    res.stats["thumbnails"] = n
    return res
