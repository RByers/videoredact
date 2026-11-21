"""The bundled samples folder is offered as a read-only source volume and never as an export destination."""
from pathlib import Path

from videoredact.server.core import Ctx


def test_samples_dir_is_source_root_not_dest(tmp_path: Path):
    samples = tmp_path / "samples"
    samples.mkdir()
    ctx = Ctx(work=tmp_path / "work", token="t", samples_dir=samples)
    assert samples.resolve() in ctx.allowed_roots()
    assert samples.resolve() not in ctx.dest_roots()


def test_no_samples_dir(tmp_path: Path):
    ctx = Ctx(work=tmp_path / "work", token="t", samples_dir=None)
    assert len(ctx.allowed_roots()) == 3      # /Volumes, the volumes root (same default) and the work root
