"""WS-RENDER: gated export back to the stick + host hygiene audit (CONTRACTS.md §8)."""
from __future__ import annotations

from pathlib import Path

from ..common.paths import JobPaths
from ..common.progress import CancelToken, ProgressFn, StageResult, null_progress
from ..contracts.models import Settings


def export(job: JobPaths, settings: Settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None, dest_dir: str = "", name: str = "",
           include_report: bool = False) -> StageResult:
    """Gate: verify report PASS for the current plan rev + render sha, no open P0, all P1 visited, source re-hash
    == ingest hash. Copies render/out.mp4 to <dest_dir>/<name or redacted_<job id>>.mp4 via a temp name + rename
    (no xattrs/AppleDouble), fsyncs, re-hashes the copy, writes export/manifest.json. Raises StageError (code 3)
    when the gate fails."""
    raise NotImplementedError("WS-RENDER: export")


def hygiene_audit(work: Path) -> dict:
    """Host residue checks for the settings screen: FileVault on (fdesetup status), work dir has
    .metadata_never_index and is Time Machine excluded (tmutil isexcluded), free space. Returns
    {"checks": [{"id", "status": "pass|warn|fail", "detail"}]}."""
    raise NotImplementedError("WS-RENDER: hygiene_audit")
