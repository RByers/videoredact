"""Residual triage (verify): confident, persistent uncovered faces block export (P0); low-score blips are
informational (P2). Pure functions, no media."""
from __future__ import annotations

from videoredact.contracts.models import Residual
from videoredact.verify import BLOCK_POLICY, residual_clusters, split_residuals


def _face(n0, n1, score, x=100.0, size=60.0, step=2.0):
    return [Residual(n=n, box=(x + step * (n - n0), 50, x + step * (n - n0) + size, 50 + size * 1.2), score=score,
                     covered=0.0) for n in range(n0, n1 + 1)]


def test_persistent_confident_face_blocks_and_is_one_item():
    rs = _face(10, 40, 0.82)
    # the tile pass reports the same face again with a slightly shifted box on even frames
    rs += [Residual(n=n, box=(r.box[0] + 3, r.box[1] - 2, r.box[2] + 4, r.box[3]), score=0.78, covered=0.0)
           for r in rs for n in [r.n] if n % 2 == 0]
    blk, info = split_residuals(rs)
    assert len(blk) == len(rs) and not info
    assert len(residual_clusters(blk)) == 1


def test_low_score_and_one_frame_blips_are_informational():
    rs = _face(10, 60, 0.45, x=400)                                 # persistent but weak: a hand / bottle
    rs += [Residual(n=5, box=(10, 10, 60, 70), score=0.66, covered=0.0)]          # one-frame blip
    rs += _face(70, 71, 0.69, x=200)                                # two-frame blip below the sure score
    rs += _face(80, 120, 0.95, x=600, size=6)                       # confident but a few pixels: noise
    blk, info = split_residuals(rs)
    assert blk == []
    assert len(info) == 4 and all(c["prio"] == "P2" for c in info)


def test_brief_but_very_confident_face_still_blocks():
    """A 1-2 frame dropout of an otherwise redacted face is a real leak."""
    rs = _face(30, 31, BLOCK_POLICY["sure_score"] + 0.02)
    blk, _ = split_residuals(rs)
    assert len(blk) == 2


def test_persistence_requires_enough_confident_hits():
    weak = _face(0, 30, 0.4)
    weak[10] = Residual(n=10, box=weak[10].box, score=0.75, covered=0.0)       # one good frame in a weak track
    assert split_residuals(weak)[0] == []
    for k in (11, 12):
        weak[k] = Residual(n=k, box=weak[k].box, score=0.6, covered=0.0)
    assert len(split_residuals(weak)[0]) == len(weak)


def test_clusters_bridge_simultaneous_detections():
    a = Residual(n=1, box=(0, 0, 50, 50), score=0.8, covered=0.0)
    b = Residual(n=1, box=(100, 0, 150, 50), score=0.8, covered=0.0)
    c = Residual(n=2, box=(40, 0, 110, 50), score=0.8, covered=0.0)      # overlaps both: one visible thing
    cl = residual_clusters([a, b, c])
    assert len(cl) == 1 and cl[0]["n0"] == 1 and cl[0]["n1"] == 2 and len(cl[0]["members"]) == 3
