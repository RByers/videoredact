"""WS-DETECT: global camera motion (CONTRACTS.md §5.5). Follow-scene regions are NOT baked here: their boxes are
composed from motion.json at materialisation time by common.plan (MotionCtx), identically in render, verify,
server preview and the JS mirror."""
from __future__ import annotations

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def compute_motion(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
                   cancel: CancelToken | None = None) -> StageResult:
    """Writes motion.json (MotionDoc): per-frame affine n-1 -> n estimated on downscaled luma (e.g. 1/4 scale,
    goodFeaturesToTrack + pyramidal LK + estimateAffinePartial2D RANSAC; ECC fallback), confidence, median
    displacement `mag`, and shot `cuts` (histogram distance). Results in display-space SOURCE px."""
    raise NotImplementedError("WS-DETECT: compute_motion")
