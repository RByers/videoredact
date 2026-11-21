"""WS-RENDER: ingest stage (CONTRACTS.md §8). Copy the source off the stick, hash, probe, index, proxy."""
from __future__ import annotations

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def ingest(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None) -> StageResult:
    """Reads job.json source.path. Writes source/src.<ext> (chmod 0444; refuse if free space < 4x size),
    probe.json (ffprobe), index.json (IndexDoc via one PyAV decode pass), proxy.mp4 (CFR, 1 proxy frame per
    source frame, <= 1920x1080, H.264 VideoToolbox, -g 12 -bf 0, rotation baked, audio AAC if present).
    Returns stats {"sha256": <source sha256>, "n_frames", "mpx_frames"}; the pipeline copies sha256 into job.json.
    Raises UnsupportedInput (exit 4) for flips/odd rotation, field-coded interlace, >1 video stream, MV-HEVC."""
    raise NotImplementedError("WS-RENDER: ingest")
