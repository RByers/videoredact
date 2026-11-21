"""Install root, work root and the per-job directory layout (CONTRACTS.md §2)."""
from __future__ import annotations

import os
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent.parent          # .../videoredact
REPO_DIR = PKG_DIR.parent


def install_root() -> Path:
    """Where vendor/ and models/ live: $VIDEOREDACT_ROOT, else the repo/bundle root."""
    return Path(os.environ.get("VIDEOREDACT_ROOT") or REPO_DIR)


def tool(name: str) -> str:
    """Path of a vendored binary (ffmpeg, ffprobe, exiftool); falls back to PATH."""
    p = install_root() / "vendor" / "bin" / name
    if p.exists():
        return str(p)
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(f"{name} not found in {p.parent} or PATH (run scripts/install_deps.sh)")
    return found


def model_path(filename: str) -> Path:
    return install_root() / "models" / filename


def work_root() -> Path:
    """$VIDEOREDACT_WORK or ~/RedactWork. Created on first use, excluded from Spotlight."""
    w = Path(os.environ.get("VIDEOREDACT_WORK") or Path.home() / "RedactWork")
    (w / "jobs").mkdir(parents=True, exist_ok=True)
    (w / "batches").mkdir(exist_ok=True)
    marker = w / ".metadata_never_index"
    if not marker.exists():
        marker.touch()
    return w


def new_job_id() -> str:
    return "j_" + secrets.token_hex(5)


def new_batch_id() -> str:
    return "b_" + time.strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(2)


def batch_path(batch_id: str, work: Path | None = None) -> Path:
    return (work or work_root()) / "batches" / f"{batch_id}.json"


@dataclass(frozen=True)
class JobPaths:
    """All paths inside one job directory. Stage functions receive this; they write only their own outputs."""
    root: Path

    @classmethod
    def for_id(cls, job_id: str, work: Path | None = None) -> "JobPaths":
        return cls((work or work_root()) / "jobs" / job_id)

    @property
    def id(self) -> str: return self.root.name
    # --- written by pipeline/server
    @property
    def job_json(self) -> Path: return self.root / "job.json"
    @property
    def progress(self) -> Path: return self.root / "progress.json"
    @property
    def cancel_flag(self) -> Path: return self.root / "CANCEL"
    @property
    def plan_ops(self) -> Path: return self.root / "plan.ops.jsonl"
    @property
    def review_state(self) -> Path: return self.root / "review_state.json"
    @property
    def audit(self) -> Path: return self.root / "audit.jsonl"
    @property
    def logs_dir(self) -> Path: return self.root / "logs"
    def log(self, stage: str) -> Path: return self.logs_dir / f"{stage}.log"
    @property
    def tmp(self) -> Path: return self.root / "tmp"
    # --- ingest (WS-RENDER)
    @property
    def source_dir(self) -> Path: return self.root / "source"
    def source(self) -> Path:
        """The read-only working copy source/src.<ext>."""
        found = sorted(self.source_dir.glob("src.*"))
        if not found:
            raise FileNotFoundError(f"no source in {self.source_dir}")
        return found[0]
    @property
    def probe(self) -> Path: return self.root / "probe.json"
    @property
    def index(self) -> Path: return self.root / "index.json"
    @property
    def proxy(self) -> Path: return self.root / "proxy.mp4"
    # --- WS-DETECT
    @property
    def motion(self) -> Path: return self.root / "motion.json"
    @property
    def detect_dir(self) -> Path: return self.root / "detect"
    @property
    def detect_meta(self) -> Path: return self.detect_dir / "meta.json"
    def detections(self, detector_id: str) -> Path: return self.detect_dir / f"{detector_id}.jsonl.gz"
    @property
    def tracks(self) -> Path: return self.root / "tracks.json"
    @property
    def plan(self) -> Path: return self.root / "plan.json"
    @property
    def review(self) -> Path: return self.root / "review.json"
    # --- WS-RENDER
    @property
    def render_dir(self) -> Path: return self.root / "render"
    @property
    def render_out(self) -> Path: return self.render_dir / "out.mp4"
    @property
    def render_meta(self) -> Path: return self.render_dir / "meta.json"
    @property
    def verify_dir(self) -> Path: return self.root / "verify"
    @property
    def verify_report(self) -> Path: return self.verify_dir / "report.json"
    @property
    def export_manifest(self) -> Path: return self.root / "export" / "manifest.json"

    def ensure(self) -> "JobPaths":
        for d in (self.root, self.logs_dir, self.tmp):
            d.mkdir(parents=True, exist_ok=True)
        return self
