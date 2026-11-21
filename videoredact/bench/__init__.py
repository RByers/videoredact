"""WS-DETECT: on-machine benchmark -> <work>/calibration.json (CONTRACTS.md §5.9; ETA model in common.eta)."""
from __future__ import annotations

from pathlib import Path

from ..common.progress import CancelToken, ProgressFn, null_progress
from ..contracts.models import Calibration


def calibrate(work: Path, sample: Path | None = None, progress: ProgressFn = null_progress,
              cancel: CancelToken | None = None) -> Calibration:
    """Time each preset's detect passes (+ head/plate/text extras), motion, and the proxy/render encoders on
    ~30 frames of `sample` (default: a synthetic 1080p clip generated with ffmpeg) and save calibration.json
    (source="bench", seconds per Mpx-frame) via common.eta.save_calibration. Must finish in < 3 min. Also the
    home of the P13 throughput experiments (CPU/CoreML concurrency, batching, static-tile skip)."""
    raise NotImplementedError("WS-DETECT: calibrate")
