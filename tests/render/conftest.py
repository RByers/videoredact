"""WS-RENDER test harness: nasty-input clips (session scoped), a job builder (ingest -> plan -> render -> verify) with
a cache, and the `slow` switch (slow tests run with VIDEOREDACT_SLOW=1 or `-m slow`)."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import inputs  # noqa: E402

from videoredact.common.jobs import update_job  # noqa: E402
from videoredact.common.jsonio import read_model  # noqa: E402
from videoredact.common.paths import JobPaths  # noqa: E402
from videoredact.contracts.models import IndexDoc, Settings  # noqa: E402

pytestmark = pytest.mark.media


def _have_media() -> bool:
    try:
        from videoredact.common.paths import tool
        tool("ffmpeg"), tool("ffprobe"), tool("exiftool")
        return True
    except FileNotFoundError:
        return False


def pytest_collection_modifyitems(config, items):
    run_slow = os.environ.get("VIDEOREDACT_SLOW") == "1" or "slow" in (config.getoption("-m") or "")
    skip_slow = pytest.mark.skip(reason="slow: set VIDEOREDACT_SLOW=1 or use -m slow")
    for it in items:
        if "tests/render/" in str(it.fspath).replace("\\", "/"):
            it.add_marker(pytest.mark.media)
            if "slow" in it.keywords and not run_slow:
                it.add_marker(skip_slow)


@pytest.fixture(scope="session")
def clips(tmp_path_factory) -> dict[str, Path]:
    if not _have_media():
        pytest.skip("ffmpeg/ffprobe/exiftool not found (set VIDEOREDACT_ROOT)")
    return inputs.make_inputs(tmp_path_factory.mktemp("clips"))


class Builder:
    """Builds jobs: new job from a clip -> ingest -> plan -> render -> verify; cached per key; `clone` copies a job
    directory so fault tests can mutate it."""

    def __init__(self, root: Path, clips: dict[str, Path]):
        self.root, self.clips, self.cache, self.k = root, clips, {}, 0

    def work(self) -> Path:
        self.k += 1
        w = self.root / f"w{self.k}"
        (w / "jobs").mkdir(parents=True)
        (w / "batches").mkdir()
        return w

    def build(self, name: str, quality: str = "standard", audio: dict | None = None, objects=None, render=True,
              verify=True, cache=True, settings: Settings | None = None, style: str | None = None) -> JobPaths:
        from videoredact.ingest import ingest
        from videoredact.render import render as do_render
        from videoredact.verify import verify as do_verify
        key = (name, quality, repr(audio), repr(objects) if objects is not None else None, render, verify, style)
        if cache and key in self.cache:
            return self.cache[key]
        s = settings or Settings(quality=quality)
        job = inputs.new_job(self.work(), self.clips[name], s)
        res = ingest(job, s)
        update_job(job, lambda d: setattr(d.source, "sha256", res.stats["sha256"]))   # what run_stage does
        ix = read_model(job.index, IndexDoc)
        inputs.write_plan(job, ix, objects if objects is not None else inputs.default_objects(ix), s, audio, style)
        if render:
            do_render(job, s)
        if render and verify:
            do_verify(job, s)
        if cache:
            self.cache[key] = job
        return job

    def clone(self, job: JobPaths) -> JobPaths:
        dst = self.work() / "jobs" / job.id
        shutil.copytree(job.root, dst, symlinks=True)
        return JobPaths(dst)


@pytest.fixture(scope="session")
def builder(clips, tmp_path_factory) -> Builder:
    return Builder(tmp_path_factory.mktemp("builds"), clips)


@pytest.fixture
def clone(builder):
    return builder.clone
