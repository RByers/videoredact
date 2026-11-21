"""WS-SERVER test fixtures: per-test work roots (fixture jobs copied from a session-built one), fake stages,
TestClient helpers. Tests never touch ~/RedactWork and never open non-loopback sockets."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fakestages  # noqa: E402
from videoredact.pipeline import registry  # noqa: E402
from videoredact.server import create_app  # noqa: E402

BASE = "http://127.0.0.1:8710"
TOKEN = "test-token-123"


@pytest.fixture(autouse=True, scope="session")
def _no_caffeinate():
    os.environ["VIDEOREDACT_NO_CAFFEINATE"] = "1"
    yield


@pytest.fixture(autouse=True)
def _reset_fakes():
    fakestages.BEHAVIOUR.clear()
    fakestages.CALLS.clear()
    fakestages.GATES.clear()
    registry.clear_overrides()
    yield
    for g in fakestages.GATES.values():
        g.set()
    registry.clear_overrides()


@pytest.fixture(scope="session")
def fx_work(tmp_path_factory):
    """One work root holding BOTH fixture jobs (j_fixture0001 rendered + j_manual0001), built once."""
    from videoredact.common.paths import tool
    try:
        tool("ffmpeg")
        tool("ffprobe")
    except FileNotFoundError:
        pytest.skip("ffmpeg/ffprobe not found (set VIDEOREDACT_ROOT)")
    from make_fixture_job import make_fixture
    work = tmp_path_factory.mktemp("srv_fixture")
    prev = os.environ.get("VIDEOREDACT_WORK")
    make_fixture(work, render=True)
    make_fixture(work, render=True, manual=True)
    if prev:
        os.environ["VIDEOREDACT_WORK"] = prev
    return work


@pytest.fixture
def work(tmp_path):
    """Fresh empty work root (+ a stick/ dir with dummy 'video' files for queue tests)."""
    w = tmp_path / "work"
    (w / "jobs").mkdir(parents=True)
    (w / "batches").mkdir()
    stick = w / "stick"
    stick.mkdir()
    for name in ("a.mp4", "b.mov"):
        (stick / name).write_bytes(b"not really a video " * 10)
    old = os.environ.get("VIDEOREDACT_WORK")
    os.environ["VIDEOREDACT_WORK"] = str(w)
    yield w
    if old:
        os.environ["VIDEOREDACT_WORK"] = old


@pytest.fixture
def fxw(fx_work, tmp_path):
    """Private copy of the fixture work root (tests mutate plans/jobs)."""
    w = tmp_path / "fxw"
    shutil.copytree(fx_work, w)
    old = os.environ.get("VIDEOREDACT_WORK")
    os.environ["VIDEOREDACT_WORK"] = str(w)
    yield w
    if old:
        os.environ["VIDEOREDACT_WORK"] = old


def make_client(w: Path, dev: bool = False, token: str = TOKEN, cookies: bool = True) -> TestClient:
    app = create_app(w, token=token, dev=dev)
    app.state.ctx.volumes_root = w / "volumes"
    app.state.ctx.extra_dest_roots = [w / "stick"]     # test stand-in for a mounted stick
    c = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    if not dev and cookies:
        c.headers["X-VR-Token"] = token
    return c


@pytest.fixture
def client(work):
    return make_client(work)


@pytest.fixture
def fxc(fxw):
    return make_client(fxw)


@pytest.fixture
def fake_stages():
    with registry.override(**fakestages.fakes()):
        yield fakestages
