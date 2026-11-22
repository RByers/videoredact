"""Runs the JS unit tests (golden vectors for materialize.js) with `node --test`; skipped when node is missing."""
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_materialize_golden_vectors_in_node():
    r = subprocess.run(["node", "--test", str(HERE / "materialize.test.mjs")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_triage_ops_in_node():
    r = subprocess.run(["node", "--test", str(HERE / "triage.test.mjs")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_static_has_triage_and_inline_reason():
    static = HERE.parent.parent / "videoredact" / "web" / "static"
    assert (static / "triage.js").exists()
    assert "prompt(" not in (static / "panels.js").read_text()
    assert "X-Can-Undo" in (static / "review.js").read_text()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_edits_tracking_clear_in_node():
    r = subprocess.run(["node", "--test", str(HERE / "edits.test.mjs")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_review_zoom_math_in_node():
    r = subprocess.run(["node", "--test", str(HERE / "zoom.test.mjs")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_state_score_filter_in_node():
    r = subprocess.run(["node", "--test", str(HERE / "state.test.mjs")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
