"""Frozen data contracts (docs/CONTRACTS.md). Pydantic v2 models for every on-disk JSON document and API body.

Every document carries "schema": "videoredact.<doc>/<major>". Coordinates are display-space source pixels
(rotation applied, SAR-corrected), floats, x1/y1 exclusive. Frame identity is the decoded-frame index n.
Changing anything here requires the integration owner: all four workstreams code against it.
"""
from __future__ import annotations

from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------- shared vocabulary
StageName = Literal["ingest", "motion", "detect", "track", "plan", "render", "verify", "export"]
STAGES: tuple[str, ...] = ("ingest", "motion", "detect", "track", "plan", "render", "verify", "export")
OVERNIGHT_STAGES: tuple[str, ...] = ("ingest", "motion", "detect", "track", "plan")
INTERACTIVE_STAGES: tuple[str, ...] = ("render", "verify", "export")
STAGE_DEPS: dict[str, tuple[str, ...]] = {
    "ingest": (), "motion": ("ingest",), "detect": ("ingest",), "track": ("detect", "motion"),
    "plan": ("track",), "render": ("plan",), "verify": ("render",), "export": ("verify",),
}
StageStateName = Literal["pending", "queued", "running", "done", "skipped", "failed", "cancelled", "stale"]
SATISFIED = ("done", "skipped")         # a dependency in one of these states is satisfied
JobStatus = Literal["queued", "processing", "failed", "cancelled", "review", "rendering", "verified", "exported"]
PresetName = Literal["fast", "balanced", "thorough"]
ObjClass = Literal["face", "head", "plate", "text", "region"]
Origin = Literal["detector", "manual", "follow_scene", "follow_object"]
KeyKind = Literal["det", "pad", "manual", "prop"]
MEASURED_KINDS = ("det", "manual", "prop")          # keys that get no motion margin (CONTRACTS.md §5)
Style = Literal["pixelate", "solid"]
Rational = tuple[int, int]
Box = tuple[float, float, float, float]
# Key = [n, x0, y0, x1, y1, kind, score]; score is the detector score for "det", else 0.
Key = tuple[int, float, float, float, float, KeyKind, float]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _schema(name: str):
    return Field(name, alias="schema")


# ---------------------------------------------------------------- settings (operator choices)
class ClassToggle(_M):
    enabled: bool
    head_fallback: Optional[bool] = None    # face only; None = preset default


class Toggle(_M):
    enabled: bool = True


class Settings(_M):
    schema_: Literal["videoredact.settings/1"] = _schema("videoredact.settings/1")
    detect: Toggle = Field(default_factory=Toggle)    # off: detect + track "skipped" (manual-only flow)
    motion: Toggle = Field(default_factory=Toggle)    # off: motion "skipped"; no follow-scene, no motion margin
    preset: PresetName = "balanced"
    classes: dict[str, ClassToggle] = Field(default_factory=lambda: {
        "face": ClassToggle(enabled=True), "plate": ClassToggle(enabled=False),
        "text": ClassToggle(enabled=False)})
    threshold: float = Field(0.5, ge=0.05, le=0.95)   # face apply threshold; candidates >= 0.1 are always stored
    style: Style = "pixelate"
    # pixelation cell size, % of the frame's shorter side (resolution-independent: 3% = 32 px at 1080p, 65 at 4K);
    # resolved to RenderParams.block_px per video by presets.block_px_for
    block_pct: float = Field(3.0, ge=0.5, le=20.0)
    margin_scale: float = Field(1.0, ge=0.0, le=4.0)  # global "buffer" multiplier on class margins
    # face/head objects that overlap a more reliable one on >= this share of their life are merged into it
    # (union of boxes, nothing lost); lower = merge more, 0 = off
    merge_overlap: float = Field(0.6, ge=0.0, le=1.0)
    audio: Literal["keep", "drop"] = "keep"
    quality: Literal["standard", "archival"] = "standard"   # VideoToolbox vs libx264/libx265

    @model_validator(mode="before")
    @classmethod
    def _legacy_block_px(cls, v: Any) -> Any:
        """Settings saved before block_pct (job.json, batches, the browser's remembered settings) carry an absolute
        block_px; read it as px at 1080p so stored jobs still validate."""
        if isinstance(v, dict) and "block_px" in v:
            v = dict(v)
            px = v.pop("block_px")
            if "block_pct" not in v and isinstance(px, (int, float)):
                v["block_pct"] = min(20.0, max(0.5, round(px / 1080 * 100, 1)))
        return v


# ---------------------------------------------------------------- job / batch state
class StageState(_M):
    state: StageStateName = "pending"
    priority: int = 0                 # higher runs first; interactive requests use 10
    attempts: int = 0
    queued_at: Optional[str] = None
    started: Optional[str] = None
    finished: Optional[str] = None
    worker_pid: Optional[int] = None
    fraction: float = 0.0             # last reported progress 0..1
    msg: str = ""
    error: Optional[str] = None
    est_s: Optional[float] = None     # estimate when queued
    elapsed_s: Optional[float] = None
    inputs: dict[str, str] = Field(default_factory=dict)    # relpath -> sha256 (or plan rev "rev:N")
    outputs: dict[str, str] = Field(default_factory=dict)
    stats: dict[str, Any] = Field(default_factory=dict)
    args: dict[str, Any] = Field(default_factory=dict)      # e.g. export {dest_dir, name}; render {force}


class SourceInfo(_M):
    path: str                          # original absolute path (on the stick); never leaves the job dir
    name: str
    size: int
    mtime: float
    volume: Optional[str] = None
    sha256: Optional[str] = None       # set by ingest


class JobDoc(_M):
    schema_: Literal["videoredact.job/1"] = _schema("videoredact.job/1")
    id: str
    batch_id: Optional[str] = None
    created: str
    label: str                          # display name (UI only)
    source: SourceInfo
    settings: Settings
    stages: dict[str, StageState]
    status: JobStatus = "queued"


class BatchDoc(_M):
    schema_: Literal["videoredact.batch/1"] = _schema("videoredact.batch/1")
    id: str
    name: str
    created: str
    settings: Settings
    jobs: list[str]
    state: Literal["running", "done", "cancelled"] = "running"
    estimate: Optional["Estimate"] = None
    started: Optional[str] = None
    finished: Optional[str] = None


class ProgressDoc(_M):
    """jobs/<id>/progress.json and the SSE "progress" event."""
    schema_: Literal["videoredact.progress/1"] = _schema("videoredact.progress/1")
    job_id: str
    stage: str
    state: StageStateName
    done: float
    total: float
    fraction: float
    msg: str = ""
    rate: Optional[float] = None       # units of `done` per second
    eta_s: Optional[float] = None      # remaining seconds for this stage
    job_eta_s: Optional[float] = None  # remaining for all queued stages of this job
    updated: str


def derive_status(stages: dict[str, StageState], verify_pass: Optional[bool] = None) -> str:
    """Normative job status from stage states (CONTRACTS.md §3)."""
    st = {k: v.state for k, v in stages.items()}
    if any(s == "failed" for s in st.values()):
        return "failed"
    if any(s == "cancelled" for s in st.values()):
        return "cancelled"
    running = [k for k, s in st.items() if s == "running"]
    if running:
        return "rendering" if running[0] in INTERACTIVE_STAGES else "processing"
    if st.get("export") == "done":
        return "exported"
    if st.get("verify") == "done" and verify_pass:
        return "verified"
    if any(st.get(k) == "queued" for k in INTERACTIVE_STAGES):
        return "rendering"
    if all(st.get(k) in SATISFIED for k in OVERNIGHT_STAGES):
        return "review"
    if any(st.get(k) == "done" for k in OVERNIGHT_STAGES):
        return "processing"
    return "queued"


# ---------------------------------------------------------------- media index
class ProxyInfo(_M):
    path: str = "proxy.mp4"
    width: int
    height: int
    fps: Rational                       # proxy frame n is presented at n/fps


class AudioInfo(_M):
    present: bool
    codec: Optional[str] = None
    channels: Optional[int] = None
    sample_rate: Optional[int] = None


class IndexDoc(_M):
    """index.json written by ingest. pts[n] in time_base units, presentation order, as decoded by PyAV."""
    schema_: Literal["videoredact.index/1"] = _schema("videoredact.index/1")
    n_frames: int
    time_base: Rational
    pts: list[int]
    keyframes: list[int]                # frame indices that are keyframes (for seeking)
    fps: Rational                       # average rate (exact rational)
    duration_s: float
    width: int                          # display width (rotation applied, SAR corrected, even)
    height: int
    coded_width: int
    coded_height: int
    rotation: Literal[0, 90, 180, 270]
    sar: Rational
    pix_fmt: str
    bit_depth: int
    color: dict[str, Optional[str]] = Field(default_factory=dict)   # primaries/trc/space/range
    hdr: bool = False
    codec: str
    proxy: ProxyInfo
    audio: AudioInfo


class FileProbe(_M):
    """Quick ffprobe of a candidate source file (no decode). Used by the settings screen + ETA."""
    path: str
    ok: bool
    error: Optional[str] = None
    size: int = 0
    duration_s: float = 0.0
    fps: float = 0.0
    n_frames: int = 0                   # from container if present, else round(duration * fps)
    width: int = 0                      # display size
    height: int = 0
    rotation: int = 0
    codec: Optional[str] = None
    has_audio: bool = False


# ---------------------------------------------------------------- motion
class MotionDoc(_M):
    """motion.json: global camera motion. T[n] maps display-space source px of frame n-1 to frame n
    (x' = a*x + b*y + c, y' = d*x + e*y + f), T[0] = identity. At a cut (n in cuts) T[n] is identity and
    must not be used to carry anything across. mag[n] = median displacement (px) of tracked points n-1 -> n."""
    schema_: Literal["videoredact.motion/1"] = _schema("videoredact.motion/1")
    n_frames: int
    analysis_scale: float               # downscale used for estimation (results are in full-res px)
    model: Literal["affine"] = "affine"
    T: list[tuple[float, float, float, float, float, float]]
    conf: list[float]                   # 0..1 inlier ratio; < 0.3 = unreliable
    mag: list[float]
    cuts: list[int]                     # frame indices that start a new shot (0 not included)


# ---------------------------------------------------------------- detections
class DetectorMeta(_M):
    id: str                             # e.g. "scrfd10g", "rtmo_head", "plate_yolov9t", "vision_text"
    model: str                          # file name in models/
    sha256: str
    classes: list[str]
    provider: str                       # "CoreML" | "CPU" | "CoreML+CPU" (split graph) | "Vision"
    store_threshold: float              # everything >= this is stored (candidates)
    apply_threshold: float              # >= this becomes a redaction object
    frames_run: int
    ms_per_frame: Optional[float] = None


class DetectMeta(_M):
    """detect/meta.json. Per-detector lines live in detect/<id>.jsonl.gz:
    {"n": 12, "d": [[x0, y0, x1, y1, score, "face"], ...]} - one line per frame the detector RAN on
    (cadence); a missing line means "not run", an empty list means "ran, found nothing"."""
    schema_: Literal["videoredact.detect/1"] = _schema("videoredact.detect/1")
    preset: PresetName
    n_frames: int
    detectors: list[DetectorMeta]
    elapsed_s: float
    stats: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------- tracks (machine output, immutable)
class TrackObject(_M):
    id: str                              # "t17"
    cls: ObjClass
    origin: Origin = "detector"
    keys: list[Key]                      # sorted by n, unique n; span = [keys[0].n, keys[-1].n]
    max_score: float = 0.0
    n_det: int = 0
    flags: list[str] = Field(default_factory=list)    # "long_gap:40-88", "edge_end", "low_score", ...
    risk: float = 0.0


class TracksDoc(_M):
    schema_: Literal["videoredact.tracks/1"] = _schema("videoredact.tracks/1")
    n_frames: int
    params: dict[str, Any] = Field(default_factory=dict)
    objects: list[TrackObject]


# ---------------------------------------------------------------- redaction plan (operator-editable)
class ClassGeometry(_M):
    margin_pct: float                    # each side, fraction of box w (x) / h (y)
    margin_up_pct: float = 0.0           # extra on top, fraction of h
    min_margin_px: float = 8.0           # codec bleed guard (PRV)


class RenderParams(_M):
    style: Style = "pixelate"
    block_px: int = 32
    margin_scale: float = 1.0
    classes: dict[str, ClassGeometry]


class AudioPlan(_M):
    mode: Literal["keep", "drop"] = "keep"
    mute: list[tuple[float, float]] = Field(default_factory=list)   # seconds, source timeline


class VideoRef(_M):
    width: int
    height: int
    n_frames: int
    fps: Rational


class PlanObject(_M):
    id: str                              # "t17" (from track) or "m3" (manual)
    cls: ObjClass
    origin: Origin
    enabled: bool = True                 # default-on (R-07)
    style: Optional[Style] = None        # None = plan.render.style
    keys: list[Key]                      # >= 1, sorted, unique n; "manual" keys are operator keyframes
    span: Optional[tuple[int, int]] = None   # explicit [start, end] frames; None = [keys[0].n, keys[-1].n]
    follow: Literal["none", "scene", "object"] = "none"   # manual regions: CONTRACTS.md §5.2
    flags: list[str] = Field(default_factory=list)
    label: str = ""
    track: Optional[str] = None          # source track id


class PlanDoc(_M):
    schema_: Literal["videoredact.plan/1"] = _schema("videoredact.plan/1")
    rev: int = 0                         # +1 per accepted ops request; 0 = untouched draft
    video: VideoRef
    render: RenderParams
    audio: AudioPlan = Field(default_factory=AudioPlan)
    objects: list[PlanObject]
    source: dict[str, str] = Field(default_factory=dict)   # {"tracks": sha256, "settings": sha256}


# ---------------------------------------------------------------- plan edit ops (POST /plan/ops)
class OpPut(_M):
    op: Literal["put"]
    object: PlanObject                   # replaces the object with this id in place, or inserts it
    at: Optional[int] = None             # insert position for a new object (default: append)


class OpDelete(_M):
    op: Literal["delete"]
    id: str


class OpSet(_M):
    op: Literal["set"]
    id: str
    enabled: Optional[bool] = None
    style: Optional[Union[Style, Literal["default"]]] = None   # "default" clears to plan default
    label: Optional[str] = None
    cls: Optional[ObjClass] = None
    follow: Optional[Literal["none", "scene", "object"]] = None


class OpBulkSet(_M):
    op: Literal["bulk_set"]
    ids: list[str]
    enabled: bool


class OpKey(_M):
    op: Literal["key"]
    id: str
    key: Key                             # insert or replace the key at key[0]; may extend the span


class OpDelKey(_M):
    op: Literal["del_key"]
    id: str
    n: int


class OpSpan(_M):
    op: Literal["span"]
    id: str
    n0: int
    n1: int


class OpSplit(_M):
    op: Literal["split"]
    id: str
    n: int                               # new object starts at n
    new_id: str


class OpAudio(_M):
    op: Literal["audio"]
    audio: AudioPlan


class OpRender(_M):
    op: Literal["render"]
    render: RenderParams


PlanOp = Union[OpPut, OpDelete, OpSet, OpBulkSet, OpKey, OpDelKey, OpSpan, OpSplit, OpAudio, OpRender]


# ---------------------------------------------------------------- review queue
class ReviewItem(_M):
    id: str
    prio: Literal["P0", "P1", "P2", "P3"]
    kind: str        # track_lost|long_gap|edge|low_score|candidate|residual|audio|no_face_head|verify_fail
    obj: Optional[str] = None
    n0: int
    n1: int
    box: Optional[Box] = None
    note: str = ""


class ReviewDoc(_M):
    """review.json (written by the plan stage); verify adds P0 items in verify/report.json residuals.
    Visit/resolution state lives in review_state.json (server-owned)."""
    schema_: Literal["videoredact.review/1"] = _schema("videoredact.review/1")
    items: list[ReviewItem]


class ReviewState(_M):
    schema_: Literal["videoredact.review_state/1"] = _schema("videoredact.review_state/1")
    visited: dict[str, str] = Field(default_factory=dict)        # item id -> iso time
    resolved: dict[str, dict[str, str]] = Field(default_factory=dict)   # id -> {"resolution","reason"}


# ---------------------------------------------------------------- render / verify / export
class RenderMeta(_M):
    schema_: Literal["videoredact.render/1"] = _schema("videoredact.render/1")
    output: str = "render/out.mp4"
    sha256: str
    plan_rev: int
    plan_sha256: str
    codec: str
    frames: int
    elapsed_s: float
    stats: dict[str, Any] = Field(default_factory=dict)


class VerifyCheck(_M):
    id: str          # frames|pts|coverage|pixelate|fidelity|container|metadata|bytescan|audio|redetect
    status: Literal["pass", "warn", "fail"]
    detail: str = ""
    frames: list[int] = Field(default_factory=list)   # offending frames (truncated to 100)


class Residual(_M):
    n: int
    box: Box
    score: float
    covered: float          # fraction of the (shrunken) validator box inside redacted pixels


class VerifyReport(_M):
    schema_: Literal["videoredact.verify/1"] = _schema("videoredact.verify/1")
    status: Literal["pass", "warn", "fail"]
    created: str
    render_sha256: str
    plan_rev: int
    plan_sha256: str
    checks: list[VerifyCheck]
    residuals: list[Residual] = Field(default_factory=list)
    validator: dict[str, Any] = Field(default_factory=dict)   # {"model","threshold","independent": bool}
    incremental: bool = False


class ExportManifest(_M):
    schema_: Literal["videoredact.export/1"] = _schema("videoredact.export/1")
    exported_at: str
    dest_dir: str
    dest_name: str
    output_sha256: str
    source_sha256: str
    plan_rev: int
    verify_sha256: str
    tool_version: str
    models: dict[str, str] = Field(default_factory=dict)
    verify_overridden: bool = False       # exported although verify FAILED (user override)


class AuditEntry(_M):
    seq: int
    t: str
    actor: Literal["cli", "ui", "worker"]
    event: str
    args: dict[str, Any] = Field(default_factory=dict)
    prev: str
    h: str


# ---------------------------------------------------------------- ETA
class Calibration(_M):
    """<work>/calibration.json. Seconds per megapixel-frame per stage and preset (display Mpx x frames)."""
    schema_: Literal["videoredact.calibration/1"] = _schema("videoredact.calibration/1")
    created: str
    source: Literal["default", "bench"]
    machine: str = ""
    cost: dict[str, dict[str, float]]          # preset -> stage -> s per Mpx-frame
    extra_cost: dict[str, float] = Field(default_factory=dict)   # "plate"/"text"/"head_off" adjustments
    per_file_s: dict[str, float] = Field(default_factory=dict)   # fixed overhead per stage per file
    copy_bytes_per_s: float = 80e6


class FileEstimate(_M):
    path: str
    n_frames: int
    mpx_frames: float
    stages: dict[str, float]                    # stage -> seconds
    total_s: float


class Estimate(_M):
    schema_: Literal["videoredact.estimate/1"] = _schema("videoredact.estimate/1")
    created: str
    preset: PresetName
    stages: list[str]
    files: list[FileEstimate]
    total_s: float
    start_at: str
    finish_at: str
    basis: Literal["default", "bench", "bench+history"]
    history_factor: float = 1.0


BatchDoc.model_rebuild()
