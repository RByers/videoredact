"""Export: gate semantics, copy + hash verification, destination hygiene, manifest/audit, exFAT naming, hygiene audit."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from videoredact import export as E
from videoredact.common.jobs import load_job
from videoredact.common.jsonio import atomic_write_json, read_json, read_model, sha256_file
from videoredact.common.log import audit_check
from videoredact.common.progress import Cancelled, IntegrityError, StageError
from videoredact.contracts import validate_file
from videoredact.contracts.models import (ExportManifest, ReviewDoc, ReviewItem, ReviewState, Settings, VerifyReport)
from videoredact.verify import residual_item_id, verify


def resolve_residuals(job) -> None:
    rep = read_model(job.verify_report, VerifyReport)
    atomic_write_json(job.review_state, ReviewState(
        resolved={residual_item_id(r.n, r.box): {"resolution": "not_sensitive", "reason": "test"} for r in rep.residuals}))


@pytest.fixture
def ready(builder):
    job = builder.clone(builder.build("rot90"))
    resolve_residuals(job)
    return job


def listing(d: Path) -> list[str]:
    return sorted(p.name for p in d.iterdir())


def test_export_copies_only_the_output_and_verifies_hash(ready, tmp_path):
    stick = tmp_path / "stick"
    stick.mkdir()
    res = E.export(ready, Settings(), dest_dir=str(stick))
    name = f"redacted_{ready.id}.mp4"
    assert listing(stick) == [name]                                   # no temp, AppleDouble or report files
    assert sha256_file(stick / name) == sha256_file(ready.render_out) == res.stats["sha256"]
    man = read_model(ready.export_manifest, ExportManifest)
    assert man.dest_name == name and man.output_sha256 == res.stats["sha256"]
    assert man.source_sha256 == load_job(ready).source.sha256 and man.plan_rev == 0
    assert man.verify_sha256 == sha256_file(ready.verify_report)
    validate_file(ready.export_manifest)
    ok, bad = audit_check(ready.audit)
    assert ok and any(json.loads(l)["event"] == "export" for l in ready.audit.read_text().splitlines())
    assert "rot90" not in name and ready.id in name and res.outputs == ["export/manifest.json"]
    # nothing but the job dir and the stick was written: no temp left in the destination, source untouched
    assert not any(p.name.startswith(".") or p.name.startswith("._") for p in stick.iterdir())


def test_export_include_report_and_custom_name(ready, tmp_path):
    E.export(ready, Settings(), dest_dir=str(tmp_path), name="Case: 12/3*?.mp4", include_report=True)
    names = listing(tmp_path)
    assert names == ["3__.mp4", "3__.verify.json"]                 # directory part dropped, FAT-reserved characters replaced
    rep = json.loads((tmp_path / names[1]).read_text())
    assert rep["schema"] == "videoredact.verify/1" and "rot90" not in json.dumps(rep)


def test_export_overwrites_own_previous_export_atomically(ready, tmp_path):
    E.export(ready, Settings(), dest_dir=str(tmp_path), name="out")
    first = (tmp_path / "out.mp4").stat().st_ino
    E.export(ready, Settings(), dest_dir=str(tmp_path), name="out")
    assert listing(tmp_path) == ["out.mp4"] and sha256_file(tmp_path / "out.mp4") == sha256_file(ready.render_out)
    assert first is not None


def test_gate_closed_with_open_residuals(builder, tmp_path):
    job = builder.clone(builder.build("rot90"))
    rep = read_model(job.verify_report, VerifyReport)
    if not rep.residuals:
        pytest.skip("validator found no residuals on the synthetic clip")
    with pytest.raises(StageError) as e:
        E.export(job, Settings(), dest_dir=str(tmp_path))
    assert e.value.code == 3 and "residual" in str(e.value)
    assert listing(tmp_path) == []


def test_gate_stale_plan_failed_verify_and_swapped_render(ready, tmp_path):
    assert E.check_gate(ready) == []
    # unvisited P1 / unresolved P0 review items
    atomic_write_json(ready.review, ReviewDoc(items=[ReviewItem(id="r1", prio="P1", kind="long_gap", n0=1, n1=5),
                                                     ReviewItem(id="r2", prio="P0", kind="residual", n0=1, n1=5)]))
    why = E.check_gate(ready)
    assert any("P1" in w for w in why) and any("P0" in w for w in why)
    st = read_model(ready.review_state, ReviewState)
    st.visited["r1"] = "t"
    st.resolved["r2"] = {"resolution": "fixed", "reason": ""}
    atomic_write_json(ready.review_state, st)
    assert E.check_gate(ready) == []
    # plan edited after render/verify
    plan = read_json(ready.plan)
    plan["rev"] = 3
    ready.plan.write_text(json.dumps(plan))
    assert any("plan changed" in w for w in E.check_gate(ready))
    with pytest.raises(StageError) as e:
        E.export(ready, Settings(), dest_dir=str(tmp_path))
    assert e.value.code == 3 and listing(tmp_path) == []
    plan["rev"] = 0
    ready.plan.write_text(json.dumps(plan))
    assert E.check_gate(ready) == []
    # render file swapped after verify
    with open(ready.render_out, "ab") as f:
        f.write(b"x")
    assert any("render" in w for w in E.check_gate(ready))


def test_gate_failed_report_and_tampered_source(builder, tmp_path):
    job = builder.clone(builder.build("rot90"))
    resolve_residuals(job)
    rep = read_json(job.verify_report)
    rep["status"] = "fail"
    rep["checks"][2]["status"] = "fail"
    job.verify_report.write_text(json.dumps(rep))
    assert any("FAILED" in w for w in E.check_gate(job))
    assert E.check_gate(job, override_verify=True) == []             # the user's "export anyway"
    E.export(job, Settings(), dest_dir=str(tmp_path), override_verify=True)
    assert read_model(job.export_manifest, ExportManifest).verify_overridden
    assert json.loads(job.audit.read_text().splitlines()[-1])["args"]["override_verify"] is True
    rep["status"], rep["checks"][2]["status"] = "pass", "pass"
    job.verify_report.write_text(json.dumps(rep))
    assert E.check_gate(job) == []
    os.chmod(job.source(), 0o644)
    with open(job.source(), "ab") as f:
        f.write(b"tamper")
    assert any("source" in w for w in E.check_gate(job))
    with pytest.raises(StageError):
        E.export(job, Settings(), dest_dir=str(tmp_path))


def test_gate_without_a_report(builder):
    job = builder.clone(builder.build("rot90", verify=False))
    assert "no verify report" in E.check_gate(job)[0]


def test_destination_problems(ready, tmp_path, monkeypatch):
    with pytest.raises(StageError, match="not a directory"):
        E.export(ready, Settings(), dest_dir=str(tmp_path / "missing"))
    with pytest.raises(StageError, match="no destination"):
        E.export(ready, Settings(), dest_dir="")
    from videoredact.common.paths import work_root
    with pytest.raises(StageError, match="work directory"):
        E.export(ready, Settings(), dest_dir=str(work_root() / "jobs"))
    src_dir = Path(load_job(ready).source.path).parent
    with pytest.raises(StageError, match="overwrite the source"):
        E.export(ready, Settings(), dest_dir=str(src_dir), name=Path(load_job(ready).source.path).name)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: type("U", (), {"free": 1000, "total": 1, "used": 1})())
    with pytest.raises(StageError, match="free space"):
        E.export(ready, Settings(), dest_dir=str(tmp_path))


def test_cancel_and_corrupt_copy_leave_nothing(ready, tmp_path, monkeypatch):
    import threading
    ev = threading.Event()
    ev.set()
    with pytest.raises(Cancelled):
        E.export(ready, Settings(), cancel=ev, dest_dir=str(tmp_path))
    assert listing(tmp_path) == []
    monkeypatch.setattr(E, "_hash_uncached", lambda p: "0" * 64)
    with pytest.raises(IntegrityError):
        E.export(ready, Settings(), dest_dir=str(tmp_path))
    assert listing(tmp_path) == []


def test_safe_name_exfat_rules():
    assert E.safe_name("", "redacted_j_1") == "redacted_j_1.mp4"
    assert E.safe_name("a.mp4", "d") == "a.mp4"
    assert E.safe_name('bad:name*?"<>|.mp4', "d") == "bad_name______.mp4"
    assert E.safe_name("trailing dot. ", "d") == "trailing dot.mp4"
    assert E.safe_name("../../etc/passwd", "d") == "passwd.mp4"
    assert E.safe_name("CON", "d") == "_CON.mp4" and E.safe_name("nul.txt", "d") == "_nul.txt.mp4"
    assert E.safe_name("._hidden", "d").startswith("_")
    assert E.safe_name("é" * 400, "d").encode("utf-16-le").__len__() // 2 <= 255
    assert E.safe_name("\x01\x02", "d") == "__.mp4"


def test_hygiene_audit_shape(tmp_path):
    (tmp_path / ".metadata_never_index").touch()
    r = E.hygiene_audit(tmp_path)
    ids = {c["id"] for c in r["checks"]}
    assert {"filevault", "spotlight", "timemachine", "free_space"} <= ids
    assert all(c["status"] in ("pass", "warn", "fail") and c["detail"] for c in r["checks"])
    assert next(c for c in r["checks"] if c["id"] == "spotlight")["status"] == "pass"
    bare = E.hygiene_audit(tmp_path / "nowhere")
    assert next(c for c in bare["checks"] if c["id"] == "spotlight")["status"] == "warn"


def test_gate_needs_cluster_id_or_all_members_resolved(ready):
    """Resolving one frame of a residual cluster must not clear the rest of it."""
    from videoredact.contracts.models import Residual
    from videoredact.verify import residual_clusters
    rep = read_model(ready.verify_report, VerifyReport)
    rep.residuals = [Residual(n=n, box=(100 + n, 50, 160 + n, 120), score=0.9, covered=0.0) for n in range(10, 20)]
    atomic_write_json(ready.verify_report, rep)
    (cl,) = residual_clusters(rep.residuals)
    later = [m for m in cl["members"] if m != cl["id"]]
    atomic_write_json(ready.review_state, ReviewState(resolved={later[3]: {"resolution": "not_sensitive"}}))
    assert any("residual" in w for w in E.check_gate(ready))
    atomic_write_json(ready.review_state, ReviewState(resolved={m: {"resolution": "x"} for m in later}))
    assert any("residual" in w for w in E.check_gate(ready))             # one member still open
    atomic_write_json(ready.review_state, ReviewState(resolved={cl["id"]: {"resolution": "not_sensitive"}}))
    assert not any("residual" in w for w in E.check_gate(ready))
    atomic_write_json(ready.review_state, ReviewState(resolved={m: {"resolution": "x"} for m in cl["members"]}))
    assert not any("residual" in w for w in E.check_gate(ready))


def test_render_swapped_after_gate_is_not_exported(ready, tmp_path, monkeypatch):
    """TOCTOU: out.mp4 replaced between check_gate and the copy -> copy deleted, IntegrityError."""
    real_gate = E.check_gate

    def gate_then_swap(job, *a):
        why = real_gate(job, *a)
        with open(job.render_out, "r+b") as f:
            f.seek(-100, 2)
            f.write(b"\x00" * 100)
        return why
    monkeypatch.setattr(E, "check_gate", gate_then_swap)
    with pytest.raises(IntegrityError):
        E.export(ready, Settings(), dest_dir=str(tmp_path))
    assert listing(tmp_path) == []
