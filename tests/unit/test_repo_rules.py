"""Repository rules: workstream import boundaries, licence list completeness, CLI wiring, no media in git."""
import ast
import importlib.util
import re
from pathlib import Path

import pytest

from videoredact.cli import build_parser, main
from videoredact.common import licenses
from videoredact.common.presets import MODELS

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "videoredact"
WS = {"detect": "D", "track": "D", "motion": "D", "bench": "D", "ingest": "R", "render": "R", "verify": "R",
      "export": "R", "server": "S", "pipeline": "S"}


def imports_of(pkg: str) -> set[str]:
    out = set()
    for f in (PKG / pkg).rglob("*.py"):
        package = ".".join(("videoredact",) + f.relative_to(PKG).parent.parts)
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level:
                    mod = importlib.util.resolve_name("." * node.level + mod, package)
                out.add(mod)
                out.update(f"{mod}.{a.name}" for a in node.names)
            elif isinstance(node, ast.Import):
                out.update(a.name for a in node.names)
    return {m.split(".")[1] for m in out if m.startswith("videoredact.") and len(m.split(".")) > 1}


@pytest.mark.parametrize("pkg", sorted(WS))
def test_workstream_import_boundaries(pkg):
    used = imports_of(pkg) - {pkg, "common", "contracts"}
    if WS[pkg] == "S":
        return                              # server/pipeline may call every stage package
    foreign = {u for u in used if WS.get(u) != WS[pkg]}
    assert not foreign, f"{pkg} imports other workstreams: {foreign}"
    if pkg == "verify":
        assert "render" not in used, "verify must not import render"


def test_common_and_contracts_import_no_workstream():
    for pkg in ("common", "contracts"):
        assert not (imports_of(pkg) & set(WS)), pkg


def test_licenses_cover_requirements_and_models():
    doc = licenses.load()
    assert "NON-COMMERCIAL" in doc["notice"]
    names = " ".join(e["name"].lower() for e in doc["entries"])
    for line in (REPO / "requirements.txt").read_text().splitlines():
        pkg = re.split(r"[=<>]", line.strip())[0].lower()
        if pkg and not pkg.startswith("#"):
            assert pkg in names or pkg.replace("-", "_") in names or pkg.split("-")[0] in names, pkg
    words = {"scrfd10g": "scrfd", "rtmo_m": "rtmo", "yunet": "yunet", "plate_yolov9t": "licence plates",
             "sface": "sface"}
    assert set(words) == set(MODELS)
    for mid, w in words.items():
        assert any(w in e["name"].lower() and e["kind"] == "model" for e in doc["entries"]), mid
    assert "| Component |" in licenses.to_markdown(doc)


def test_model_hashes_match_deps_lock():
    lock = (REPO / "scripts" / "deps.lock").read_text()
    for m in MODELS.values():
        assert m["sha256"] in lock, m["file"]


def test_cli_wiring(capsys):
    ap = build_parser()
    for cmd in ("serve", "worker", "run", "new", "ingest", "motion", "detect", "track", "plan", "render", "verify",
                "export", "estimate", "probe", "bench", "status", "log", "purge", "licenses", "schemas"):
        assert cmd in ap._subparsers._group_actions[0].choices
    assert main(["licenses", "--markdown"]) == 0
    assert "NON-COMMERCIAL" in capsys.readouterr().out


def test_no_media_tracked():
    import subprocess
    files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout.split()
    bad = [f for f in files if Path(f).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".onnx", ".gz",
                                                          ".ogv", ".zip"}]
    assert not bad
    big = [f for f in files if (REPO / f).exists() and (REPO / f).stat().st_size > 1_000_000]
    assert not big
