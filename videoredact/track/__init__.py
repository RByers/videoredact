"""WS-DETECT: tracking, draft plan and follow-object (CONTRACTS.md §5.1-5.2, §8)."""
from __future__ import annotations

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Box, Key, Settings


def track(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
          cancel: CancelToken | None = None) -> StageResult:
    """detect/*.jsonl.gz + motion.json -> tracks.json (TracksDoc). Leak-prevention chain (ARCHITECTURE §7):
    every detection >= apply threshold belongs to an object; gap fill, fragment linking, explicit pad keys;
    never link/interpolate across motion.cuts. If motion was skipped (no motion.json) there is no cut information:
    record params {"cuts": "unknown"} and add one P1 review item "no_cut_info"."""
    raise NotImplementedError("WS-DETECT: track")


def draft_plan(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
               cancel: CancelToken | None = None, force: bool = False) -> StageResult:
    """tracks.json -> plan.json (PlanDoc rev 0, every object enabled, render params from
    common.presets.default_render_params(settings), audio.mode from settings) + review.json (risk items).
    Refuses (StageError) to overwrite a plan with rev > 0 unless force=True (then archives it as plan.rev<N>.json).
    If detect/track were skipped (settings.detect.enabled false; no tracks.json) it writes
    common.plan.empty_plan(...) and an empty review.json: the manual-only flow. Detector tracks get follow "none"."""
    raise NotImplementedError("WS-DETECT: draft_plan")


def follow_object(job: JobPaths, n: int, box: Box, direction: str = "both", max_s: float = 10.0,
                  progress: ProgressFn = null_progress, cancel: CancelToken | None = None
                  ) -> tuple[list[Key], list[int], dict[str, str]]:
    """Follow-object: OpenCV CSRT (or LK on the box) from frame n forward and/or backward on display-space source
    frames (common.video.FrameReader) until lost (confidence drop, box jump > 50 % of its size), a cut, max_s,
    or the clip end. Detector boxes overlapping the track (IoU >= 0.3) may snap it. Returns (keys, lost, stopped):
    keys [m, x0, y0, x1, y1, "prop", 0.0] compacted at 1 px error (key at n: "manual"), lost = frames where it
    stopped because tracking failed, stopped = {"forward": "lost|cut|limit|end", ...}. Target < 5 s for 10 s."""
    raise NotImplementedError("WS-DETECT: follow_object")
