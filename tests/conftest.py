"""Shared pytest setup. Run from the repo root:
    VIDEOREDACT_ROOT=<install root with .venv, vendor/, models/> <root>/.venv/bin/python -m pytest
Tests never touch ~/RedactWork: VIDEOREDACT_WORK is pointed at a temp dir for the whole session."""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "fixtures"))


@pytest.fixture(autouse=True, scope="session")
def _work_root(tmp_path_factory):
    os.environ["VIDEOREDACT_WORK"] = str(tmp_path_factory.mktemp("work"))
    yield


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """R-01: tests may only talk to loopback."""
    real = socket.socket.connect

    def guarded(self, addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and not host.startswith("/"):
            raise RuntimeError(f"non-loopback connect blocked in tests: {host}")
        return real(self, addr)
    monkeypatch.setattr(socket.socket, "connect", guarded)


def have_ffmpeg() -> bool:
    try:
        from videoredact.common.paths import tool
        tool("ffmpeg")
        tool("ffprobe")
        return True
    except FileNotFoundError:
        return False


@pytest.fixture(scope="session")
def fixture_work(tmp_path_factory) -> Path:
    """One work root holding BOTH fixture jobs (j_fixture0001 rendered + j_manual0001), built once per session and
    shared by every suite (read-only: tests copy a job or the whole root before mutating). Skips without ffmpeg."""
    if not have_ffmpeg():
        pytest.skip("ffmpeg/ffprobe not found (set VIDEOREDACT_ROOT)")
    from make_fixture_job import make_fixture
    work = tmp_path_factory.mktemp("fixture_work")
    prev = os.environ.get("VIDEOREDACT_WORK")
    make_fixture(work, render=True)
    make_fixture(work, render=True, manual=True)
    if prev:
        os.environ["VIDEOREDACT_WORK"] = prev
    return work


@pytest.fixture(scope="session")
def fixture_job(fixture_work):
    """The synthetic fixture job (rendered)."""
    from make_fixture_job import JOB_ID
    from videoredact.common.paths import JobPaths
    return JobPaths.for_id(JOB_ID, fixture_work)


@pytest.fixture(scope="session")
def manual_job(fixture_work):
    """Manual-only fixture job (decision 11: no detections, no motion data)."""
    from make_fixture_job import MANUAL_JOB_ID
    from videoredact.common.paths import JobPaths
    return JobPaths.for_id(MANUAL_JOB_ID, fixture_work)
