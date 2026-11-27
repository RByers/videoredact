"""WS-RENDER: gated export back to the stick + host hygiene audit (CONTRACTS.md section 8; ARCHITECTURE section 14).

Gate (all must hold, else StageError code 3 listing every failure): current verify report that is not `fail` (render
sha + plan sha match the render meta and the current plan; re-hashed from disk), every residual detection and every
P0 review item resolved, every P1 item visited or resolved, the working copy of the source still hashes to the
ingest hash. Only `<name>.mp4` (+ `<name>.verify.json` if requested) is written to the destination; temp name +
rename, no xattrs / AppleDouble, fsync, uncached re-hash of the copy. Working files never go to the stick.
"""
from __future__ import annotations

import errno
import fcntl
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import videoredact as _pkg
from ..common import presets
from ..common.jobs import load_job
from ..common.jsonio import atomic_write_json, read_json, read_model, sha256_file, sha256_json
from ..common.log import audit_append, now_iso, stage_logger
from ..common.paths import JobPaths, work_root
from ..common.progress import (Cancelled, CancelToken, IntegrityError, ProgressFn, StageError, StageResult,
                               null_progress)
from ..contracts.models import ExportManifest, PlanDoc, RenderMeta, ReviewDoc, ReviewState, VerifyReport
from ..verify import residual_clusters

__all__ = ["export", "hygiene_audit", "check_gate", "safe_name"]

CHUNK = 8 << 20
F_NOCACHE = getattr(fcntl, "F_NOCACHE", 48)
F_FULLFSYNC = getattr(fcntl, "F_FULLFSYNC", 51)
_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_name(name: str, default: str) -> str:
    """exFAT/FAT/NTFS-safe file name ending in .mp4: no reserved characters, no trailing dots/spaces, not a reserved
    device name, <= 255 UTF-16 units. Directory parts are dropped."""
    n = (name or "").strip().replace("\\", "/").split("/")[-1]
    if n.lower().endswith(".mp4"):
        n = n[:-4]
    n = _BAD.sub("_", n).strip(" .")
    if not n or n.startswith("._"):
        n = default if not n else "_" + n.lstrip("._")
    if n.split(".")[0].lower() in _RESERVED:
        n = "_" + n
    while len((n + ".mp4").encode("utf-16-le")) // 2 > 255:
        n = n[:-1]
    return n + ".mp4"


# ------------------------------------------------------------------------------------------------ gate
def check_gate(job: JobPaths, override_verify: bool = False) -> list[str]:
    """Every reason the export gate is closed (empty list = open). override_verify: the user chose to export despite
    a FAILED verify report (demo escape hatch); every other gate condition still applies."""
    why: list[str] = []
    try:
        doc = load_job(job)
    except Exception as e:  # noqa: BLE001
        return [f"job.json unreadable: {e.__class__.__name__}"]
    if not (job.verify_report.exists() and job.render_meta.exists() and job.render_out.exists()):
        return ["no verify report for a render (run render and verify)"]
    try:
        rep = read_model(job.verify_report, VerifyReport)
        meta = read_model(job.render_meta, RenderMeta)
        plan = read_model(job.plan, PlanDoc)
    except Exception as e:  # noqa: BLE001
        return [f"report/meta/plan unreadable: {e.__class__.__name__}"]
    psha = sha256_json(plan)
    out_sha = sha256_file(job.render_out)
    if out_sha != meta.sha256:
        why.append("render/out.mp4 differs from render/meta.json")
    if rep.render_sha256 != out_sha:
        why.append("verify report is not for the current render (render sha mismatch)")
    if rep.plan_sha256 != psha or meta.plan_sha256 != psha:
        why.append("plan changed since render/verify (re-render and verify)")
    if rep.status == "fail" and not override_verify:
        bad = [c.id for c in rep.checks if c.status == "fail"]
        why.append(f"verify FAILED ({', '.join(bad)})")
    state = read_model(job.review_state, ReviewState) if job.review_state.exists() else ReviewState()
    done = set(state.visited) | set(state.resolved)
    # a cluster is resolved by its own id (what the review UI resolves) or by ALL its member ids; resolving one
    # frame of a long cluster must not clear the rest
    open_res = [c for c in residual_clusters(rep.residuals)
                if not (c["id"] in state.resolved or all(m in state.resolved for m in c["members"]))]
    if open_res:
        why.append(f"{len(open_res)} open residual detection(s) (P0) from verify")
    if job.review.exists():
        items = read_model(job.review, ReviewDoc).items
        p0 = [i for i in items if i.prio == "P0" and i.id not in state.resolved]
        p1 = [i for i in items if i.prio == "P1" and i.id not in done]
        if p0:
            why.append(f"{len(p0)} unresolved P0 review item(s)")
        if p1:
            why.append(f"{len(p1)} unvisited P1 review item(s)")
    want = doc.source.sha256 or _marker_sha(job)
    if not want:
        why.append("no ingest hash recorded for the source")
    else:
        try:
            if sha256_file(job.source()) != want:
                why.append("working copy of the source no longer matches the ingest hash")
        except FileNotFoundError:
            why.append("source working copy missing")
    return why


def _marker_sha(job: JobPaths) -> Optional[str]:
    try:
        return read_json(job.source_dir / "ingest.json").get("sha256")
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------------------------------------ copy
def _fullsync(fd: int) -> None:
    try:
        fcntl.fcntl(fd, F_FULLFSYNC)
    except OSError:
        os.fsync(fd)


def _strip_xattrs(path: Path) -> None:
    try:
        for a in os.listxattr(path):
            try:
                os.removexattr(path, a)
            except OSError:
                pass
    except (OSError, AttributeError):
        pass


def _hash_uncached(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        try:
            fcntl.fcntl(f.fileno(), F_NOCACHE, 1)
        except OSError:
            pass
        while b := f.read(CHUNK):
            h.update(b)
    return h.hexdigest()


def _copy_to(src: Path, dest_dir: Path, final: str, progress: ProgressFn, cancel: CancelToken | None,
             lo: float, hi: float) -> tuple[Path, str]:
    import hashlib
    tmp = dest_dir / f".{final}.part"
    dest = dest_dir / final
    total = src.stat().st_size
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            done = 0
            while b := fi.read(CHUNK):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                h.update(b)
                fo.write(b)
                done += len(b)
                progress(lo + (hi - lo) * done / max(1, total), 1.0, "copying to destination")
            fo.flush()
            _fullsync(fo.fileno())
        _strip_xattrs(tmp)
        os.replace(tmp, dest)
        dfd = os.open(dest_dir, os.O_RDONLY)
        try:
            _fullsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _strip_xattrs(dest)
    if _hash_uncached(dest) != h.hexdigest():
        dest.unlink(missing_ok=True)
        raise IntegrityError("copy on the destination does not hash like the source file (write error); nothing kept")
    return dest, h.hexdigest()


def _remove_appledouble(dest_dir: Path, names: list[str]) -> None:
    for n in names:
        for cand in (dest_dir / f"._{n}", dest_dir / f"._.{n}.part"):
            try:
                if cand.exists() and cand.stat().st_size < (1 << 20):
                    cand.unlink()
            except OSError:
                pass


def export(job: JobPaths, settings, progress: ProgressFn = null_progress,
           cancel: CancelToken | None = None, dest_dir: str = "", name: str = "",
           include_report: bool = False, override_verify: bool = False) -> StageResult:
    """Gate: verify report PASS for the current plan rev + render sha, no open P0, all P1 visited, source re-hash
    == ingest hash (a `warn` report is accepted: its residuals must be resolved). Copies render/out.mp4 to
    <dest_dir>/<name or redacted_<job id>>.mp4 via a temp name + rename (no xattrs/AppleDouble), fsyncs, re-hashes
    the copy, writes export/manifest.json (+ <name>.verify.json if include_report). Raises StageError (code 3)
    when the gate fails, code 2 for an unusable destination. override_verify=True exports despite a FAILED verify
    report (recorded in the manifest and the audit log)."""
    log = stage_logger(job, "export")
    if not dest_dir:
        raise StageError("export: no destination directory given", 2)
    d = Path(dest_dir).expanduser()
    if not d.is_dir():
        raise StageError(f"export: destination is not a directory (is the drive mounted?): {d}", 2)
    wr = work_root().resolve()
    if d.resolve() == wr or wr in d.resolve().parents:
        raise StageError("export: refusing to write into the work directory", 2)
    if not os.access(d, os.W_OK):
        raise StageError(f"export: destination is not writable: {d}", 2)
    why = check_gate(job, override_verify)
    if why:
        log.error("gate closed: %s", why)
        raise StageError("export gate closed: " + "; ".join(why), 3)
    doc = load_job(job)
    final = safe_name(name, f"redacted_{job.id}")
    src_name = (doc.source.name or "").lower()
    if final.lower() == src_name or (d / final).resolve() == Path(doc.source.path).resolve():
        raise StageError("export: the output name would overwrite the source file; choose another name", 2)
    size = job.render_out.stat().st_size
    free = shutil.disk_usage(d).free
    if free < size * 1.02 + (16 << 20):
        raise StageError(f"export: not enough free space on the destination ({free / 1e6:.0f} MB free, "
                         f"{size / 1e6:.0f} MB needed)", 2)
    progress(0, 1, "export: gate open")
    meta = read_model(job.render_meta, RenderMeta)
    verified_sha = read_model(job.verify_report, VerifyReport).render_sha256
    dest, sha = _copy_to(job.render_out, d, final, progress, cancel, 0.0, 0.95)
    if sha != meta.sha256 or sha != verified_sha:
        # TOCTOU: render/out.mp4 was replaced between the gate check and the copy; never ship unverified bytes
        dest.unlink(missing_ok=True)
        log.error("export aborted: copied bytes %s != verified render %s", sha, meta.sha256)
        raise IntegrityError("export: the render changed after the gate check (copied bytes do not match the "
                             "verified render); nothing kept, re-run verify")
    written = [final]
    rep_name = None
    if include_report:
        rep = read_json(job.verify_report)
        rep_name = final[:-4] + ".verify.json"
        atomic_write_json(d / rep_name, rep)
        _strip_xattrs(d / rep_name)
        written.append(rep_name)
    _remove_appledouble(d, written)
    atomic_write_json(job.export_manifest, ExportManifest(
        exported_at=now_iso(), dest_dir=str(d), dest_name=final, output_sha256=sha,
        source_sha256=doc.source.sha256 or _marker_sha(job) or "", plan_rev=meta.plan_rev,
        verify_sha256=sha256_file(job.verify_report), tool_version=_pkg.__version__,
        models={k: v["sha256"] for k, v in presets.MODELS.items() if k == "yunet"},
        verify_overridden=override_verify and read_model(job.verify_report, VerifyReport).status == "fail"))
    audit_append(job, "worker", "export", {"name": final, "sha256": sha, "bytes": size, "report": bool(rep_name),
                                           "override_verify": bool(override_verify)})
    progress(1, 1, "exported")
    log.info("exported %s (%d bytes, sha256 %s)", final, size, sha)
    return StageResult(outputs=["export/manifest.json"], stats={"dest_name": final, "bytes": size, "sha256": sha})


# ------------------------------------------------------------------------------------------------ hygiene
def _run(cmd: list[str], timeout: float = 8.0) -> Optional[str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired):
        return None


def hygiene_audit(work: Path) -> dict:
    """Host residue checks for the settings screen: FileVault on (fdesetup status), work dir has
    .metadata_never_index and is Time Machine excluded (tmutil isexcluded), free space, private permissions.
    Returns {"checks": [{"id", "status": "pass|warn|fail", "detail"}]}."""
    work = Path(work)
    checks: list[dict] = []

    def add(i: str, s: str, d: str) -> None:
        checks.append({"id": i, "status": s, "detail": d})
    out = _run(["/usr/bin/fdesetup", "status"])
    if out is None:
        add("filevault", "warn", "could not run fdesetup; confirm FileVault is on (System Settings > Privacy)")
    elif "is on" in out.lower():
        add("filevault", "pass", "FileVault is on")
    elif "is off" in out.lower():
        add("filevault", "fail", "FileVault is OFF: deleted job files can be recovered from the SSD")
    else:
        add("filevault", "warn", "FileVault status unclear: " + out[:80])
    if (work / ".metadata_never_index").exists():
        add("spotlight", "pass", "work directory excluded from Spotlight (.metadata_never_index)")
    else:
        add("spotlight", "warn", "work directory is not excluded from Spotlight (.metadata_never_index missing)")
    out = _run(["/usr/bin/tmutil", "isexcluded", str(work)])
    if out is None:
        add("timemachine", "warn", "could not run tmutil; exclude the work directory from Time Machine")
    elif "[Excluded]" in out:
        add("timemachine", "pass", "work directory is excluded from Time Machine")
    else:
        add("timemachine", "warn", "work directory is included in Time Machine backups (tmutil addexclusion)")
    try:
        free = shutil.disk_usage(work if work.exists() else work.parent).free
        gb = free / 1e9
        add("free_space", "fail" if gb < 5 else "warn" if gb < 20 else "pass", f"{gb:.1f} GB free on the work disk")
    except OSError:
        add("free_space", "warn", "could not read free space")
    try:
        mode = work.stat().st_mode & 0o077
        add("permissions", "pass" if not mode else "warn",
            "work directory is private" if not mode else "work directory is readable by other users (chmod 700)")
    except OSError:
        pass
    return {"checks": checks}
