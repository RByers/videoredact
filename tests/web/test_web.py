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
