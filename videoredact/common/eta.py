"""ETA model (ARCHITECTURE §9). Cost of a stage for one file:
    seconds = per_file_s[stage] + cost[preset][stage] * Mpx * frames  (+ extras)  * history factor
    + bytes / copy_bytes_per_s for ingest (copy off the stick) and export (copy to the stick).
Defaults come from PRC/PRV per-op timings on the M1 [A]; `bench.calibrate()` overwrites <work>/calibration.json
with on-machine numbers; every finished stage appends actual vs. estimated seconds to <work>/history.jsonl and
the median ratio of recent runs (per stage + preset) scales later estimates.
"""
from __future__ import annotations

import datetime as dt
import json
import statistics
from pathlib import Path
from typing import Iterable, Optional

from ..contracts.models import Calibration, Estimate, FileEstimate, FileProbe, OVERNIGHT_STAGES, Settings
from .jsonio import append_jsonl, atomic_write_json
from .presets import class_enabled, head_fallback, stage_enabled

# s per Mpx-frame; measured on the M1 at 1080p (mixkit_4437, SCRFD on the Neural Engine (2 lanes) + split RTMO on
# the GPU, in concurrent worker threads): total detect fast 26 ms, balanced 137, thorough 220 per frame incl. the
# preset's default head pass (extra_cost head_*, split off in proportion to the detectors' own times), i.e. ~0.8 / 4 /
# 7 machine-min per video-min (was 81 / 326 / 680 with SCRFD on the GPU, 96 / 428 / 776 with the detectors run one
# after the other, 172 / 1174 / 2104 before the CoreML graph fixes). RTMO is now the longer of the two.
_FACE = {"fast": 0.0125, "balanced": 0.023, "thorough": 0.043}
# verify: measured on the same 1080p clip (937 frames, YuNet on CoreML overlapped with the pixel checks): 39 ms per
# frame = 0.019 s per Mpx-frame, ~1.2 machine-min per video-min (was 75 ms with YuNet on the CPU); short 720p clips
# measure ~0.03 (tiles are a larger share per Mpx, fixed costs count more)
# plan: dominated by the objects-list thumbnails, one sequential source decode over the frames holding objects
# (4K VP9 measured 33 ms per frame = 0.004 s per Mpx-frame; an upper bound, sparse objects decode less)
_COMMON = {"ingest": 0.005, "motion": 0.002, "track": 0.0005, "plan": 0.004, "render": 0.0035,
           "verify": 0.02, "export": 0.0005}


def default_calibration() -> Calibration:
    cost = {p: {**_COMMON, "detect": f} for p, f in _FACE.items()}
    extra = {"head_fast": 0.008, "head_balanced": 0.043, "head_thorough": 0.064,
             "plate_fast": 0.017, "plate_balanced": 0.025, "plate_thorough": 0.051, "text": 0.005}
    per_file = {"ingest": 2.0, "motion": 0.5, "detect": 5.0, "track": 1.0, "plan": 0.5, "render": 2.0,
                "verify": 5.0, "export": 1.0}
    return Calibration(created=_iso(dt.datetime.now().astimezone()), source="default", cost=cost,
                       extra_cost=extra, per_file_s=per_file)


def _iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def load_calibration(work: Path) -> Calibration:
    p = work / "calibration.json"
    if p.exists():
        try:
            return Calibration.model_validate_json(p.read_text())
        except ValueError:
            pass
    return default_calibration()


def save_calibration(work: Path, cal: Calibration) -> None:
    atomic_write_json(work / "calibration.json", cal)


def record_history(work: Path, job_id: str, stage: str, preset: str, mpx_frames: float, est_s: float,
                   actual_s: float) -> None:
    append_jsonl(work / "history.jsonl", {"t": _iso(dt.datetime.now().astimezone()), "job": job_id,
                                          "stage": stage, "preset": preset, "mpx_frames": round(mpx_frames, 1),
                                          "est_s": round(est_s, 2), "actual_s": round(actual_s, 2)})


def history_factors(work: Path, last: int = 20) -> dict[tuple[str, str], float]:
    """{(stage, preset): median(actual/est) of the last `last` runs}, clipped to [0.25, 4]; needs >= 3 runs."""
    p = work / "history.jsonl"
    if not p.exists():
        return {}
    rows: dict[tuple[str, str], list[float]] = {}
    for line in p.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("est_s", 0) > 0:
            rows.setdefault((r["stage"], r["preset"]), []).append(r["actual_s"] / r["est_s"])
    return {k: min(4.0, max(0.25, statistics.median(v[-last:]))) for k, v in rows.items() if len(v) >= 3}


def stage_seconds(stage: str, probe: FileProbe, settings: Settings, cal: Calibration) -> float:
    if not stage_enabled(settings, stage):
        return 0.0
    mpxf = probe.width * probe.height / 1e6 * probe.n_frames
    c = cal.cost[settings.preset].get(stage, 0.0)
    if stage == "detect":
        if not class_enabled(settings, "face"):
            c = 0.0
        if head_fallback(settings):
            c += cal.extra_cost.get(f"head_{settings.preset}", 0.0)
        if class_enabled(settings, "plate"):
            c += cal.extra_cost.get(f"plate_{settings.preset}", 0.0)
        if class_enabled(settings, "text"):
            c += cal.extra_cost.get("text", 0.0)
    if stage == "plan" and not stage_enabled(settings, "detect"):
        c = 0.0                                     # empty manual-only plan: no objects, no thumbnails to decode
    s = cal.per_file_s.get(stage, 0.0) + c * mpxf
    if stage in ("ingest", "export"):
        s += probe.size / cal.copy_bytes_per_s
    return s


def estimate_cost(probes: Iterable[FileProbe], settings: Settings, stages: Iterable[str] = OVERNIGHT_STAGES,
                  start_at: Optional[dt.datetime] = None, calibration: Optional[Calibration] = None,
                  factors: Optional[dict[tuple[str, str], float]] = None) -> Estimate:
    """Predicted seconds per file and stage, total, and finish clock time. Unreadable files cost 0."""
    cal = calibration or default_calibration()
    factors = factors or {}
    stages = list(stages)
    start = start_at or dt.datetime.now().astimezone()
    files = []
    for p in probes:
        if not p.ok:
            files.append(FileEstimate(path=p.path, n_frames=0, mpx_frames=0.0, stages={}, total_s=0.0))
            continue
        st = {s: stage_seconds(s, p, settings, cal) * factors.get((s, settings.preset), 1.0) for s in stages}
        files.append(FileEstimate(path=p.path, n_frames=p.n_frames,
                                  mpx_frames=round(p.width * p.height / 1e6 * p.n_frames, 1),
                                  stages={k: round(v, 1) for k, v in st.items()}, total_s=round(sum(st.values()), 1)))
    total = round(sum(f.total_s for f in files), 1)
    basis = "default" if cal.source == "default" else ("bench+history" if factors else "bench")
    return Estimate(created=_iso(dt.datetime.now().astimezone()), preset=settings.preset, stages=stages, files=files,
                    total_s=total, start_at=_iso(start), finish_at=_iso(start + dt.timedelta(seconds=total)),
                    basis=basis, history_factor=factors.get(("detect", settings.preset), 1.0))
