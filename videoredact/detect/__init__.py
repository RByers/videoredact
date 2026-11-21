"""WS-DETECT: detection stage (CONTRACTS.md §5.6, §8). Pluggable backends: each detector is an adapter with
id, model file, provider and detect(bgr_frame) -> [[x0, y0, x1, y1, score, cls], ...]."""
from __future__ import annotations

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def detect(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None) -> StageResult:
    """Runs the preset's passes (common.presets.PRESETS) on display-space frames (common.video.to_display_bgr):
    SCRFD-10G full/tiles/up2 (CoreML EP), RTMO-m head boxes if head_fallback(settings), plates/text if enabled.
    Uses motion.json cuts + mag to run the full set at cuts and fast motion. Writes detect/<id>.jsonl.gz per
    detector (faces stored from score 0.1) + detect/meta.json. Must checkpoint so a restart resumes (e.g.
    detect/<id>.part.jsonl appended per chunk, renamed at the end). progress(done_frames, n_frames)."""
    raise NotImplementedError("WS-DETECT: detect")
