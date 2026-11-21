"""WS-RENDER: independent verification (CONTRACTS.md §5.8). MUST NOT import videoredact.render (import test).
Source frames via the ffmpeg CLI, output via PyAV; reference painting via common.paint (shared by contract)."""
from __future__ import annotations

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def verify(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None, incremental: bool | None = None) -> StageResult:
    """render/out.mp4 vs source + plan -> verify/report.json (VerifyReport). Checks: frames, pts, coverage (solid
    flat / pixelate cells == block means of the source over the cell, within codec tolerance), outside-box
    fidelity, container whitelist, exiftool + raw byte scan, audio decision, re-detection with the validator
    (YuNet 2023mar, a different model family from the SCRFD pipeline). incremental=None: auto (only frames whose
    coverage shrank vs. the last passing report). Must work for manual-only jobs (detect/motion "skipped": no
    detect/, no motion.json): expected boxes come from the same common.plan.materialise_all + motion_context."""
    raise NotImplementedError("WS-RENDER: verify")
