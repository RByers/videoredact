"""WS-RENDER: renderer (CONTRACTS.md §8; ARCHITECTURE §12). PyAV decode -> common.paint.paint_planes -> encode."""
from __future__ import annotations

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def render(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None, force: bool = False) -> StageResult:
    """plan.json (+ motion.json if present) -> render/out.mp4 + render/meta.json (RenderMeta, plan_rev/plan_sha256).
    Boxes = common.plan.materialise_all(plan, motion_context(motion.json or None)) mapped with common.video.display_box_to_planes; paint with
    common.paint.paint_planes. Per-frame pts + time base preserved, rotation baked, VideoToolbox H.264 (SDR) /
    HEVC Main10 (HDR), libx264/x265 if settings.quality == "archival"; SEI stripped; no metadata; audio per
    plan.audio (AAC re-encode, mute ranges zeroed, never packet copy)."""
    raise NotImplementedError("WS-RENDER: render")


def preview_frame(job: JobPaths, n: int, mode: str = "final"):
    """RGB uint8 array of frame n exactly as render paints it (mode "final") or unredacted ("source"). Used by
    the server for GET /api/jobs/{id}/frame/{n}.png. Same code path as render (decode -> planes -> paint)."""
    raise NotImplementedError("WS-RENDER: preview_frame")
