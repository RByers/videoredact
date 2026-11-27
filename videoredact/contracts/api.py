"""REST request/response bodies that are not already on-disk documents (docs/CONTRACTS.md §9)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import Field

from .models import (_M, Box, Estimate, FileProbe, JobStatus, PlanObject, PlanOp, Settings, StageState,
                     Style)


class Volume(_M):
    path: str                    # "/Volumes/STICK"
    name: str
    total_bytes: int
    free_bytes: int
    writable: bool
    removable: Optional[bool] = None


class FileEntry(_M):
    path: str
    rel: str
    size: int
    mtime: float
    video: bool                   # extension in VIDEO_EXTS


class ProbeRequest(_M):
    paths: list[str]


class EstimateRequest(_M):
    paths: list[str]
    settings: Settings
    start_at: Optional[str] = None       # ISO; default now (or after the current queue drains)


class CreateBatchRequest(_M):
    name: str = ""
    paths: list[str]
    settings: Settings
    start: bool = True


class JobSummary(_M):
    id: str
    batch_id: Optional[str]
    label: str
    status: JobStatus
    stages: dict[str, StageState]
    duration_s: Optional[float] = None
    n_frames: Optional[int] = None
    eta_s: Optional[float] = None         # remaining for this job's queued stages
    finish_at: Optional[str] = None
    plan_rev: Optional[int] = None
    verify_status: Optional[str] = None


class BatchSummary(_M):
    id: str
    name: str
    created: str
    state: str
    settings: Settings
    jobs: list[JobSummary]
    estimate: Optional[Estimate] = None
    eta_s: Optional[float] = None
    finish_at: Optional[str] = None


class RunStagesRequest(_M):
    stages: list[str]                     # e.g. ["render","verify"]; deps already done are not re-run
    force: bool = False                   # re-run even if inputs unchanged
    args: dict[str, Any] = Field(default_factory=dict)


class RetryRequest(_M):
    stage: Optional[str] = None           # default: first failed/cancelled stage


class OpsRequest(_M):
    base_rev: int
    ops: list[PlanOp]
    actor_note: str = ""


class OpsResponse(_M):
    rev: int
    plan_sha256: str
    changed: list[str]                    # object ids touched
    can_undo: bool
    can_redo: bool


class FollowSceneRequest(_M):
    """Build a follow="scene" region (no tracking run: boxes come from motion.json at materialisation)."""
    n: int
    box: Box
    n0: Optional[int] = None              # default: start of the shot containing n
    n1: Optional[int] = None              # default: end of the shot containing n
    cls: Literal["region", "face", "head", "plate", "text"] = "region"
    style: Optional[Style] = None


class FollowObjectRequest(_M):
    n: int
    box: Box
    direction: Literal["both", "forward", "backward"] = "both"
    max_s: float = 10.0
    cls: Literal["region", "face", "head", "plate", "text"] = "face"


class FollowResponse(_M):
    object: PlanObject                    # NOT yet in the plan: client adds it with an OpPut
    lost: list[int] = Field(default_factory=list)   # frames where tracking stopped (markers)
    stopped: dict[str, str] = Field(default_factory=dict)   # {"forward": "lost|cut|limit|end", ...}


class ExportRequest(_M):
    dest_dir: str
    name: str = ""                        # default "redacted_<job id>"; never derived from the source name
    include_report: bool = False
    override_verify: bool = False         # export even though verify FAILED (user override)


class VisitRequest(_M):
    item_id: str
    resolution: Optional[Literal["accepted", "fixed", "not_sensitive"]] = None
    reason: str = ""


class ErrorBody(_M):
    error: str
    detail: str = ""


__all__ = ["Volume", "FileEntry", "ProbeRequest", "EstimateRequest", "CreateBatchRequest", "JobSummary",
           "BatchSummary", "RunStagesRequest", "RetryRequest", "OpsRequest", "OpsResponse", "FollowSceneRequest",
           "FollowObjectRequest", "FollowResponse", "ExportRequest", "VisitRequest", "ErrorBody", "FileProbe",
           "Estimate"]
