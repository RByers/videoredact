"""Golden vectors for the normative materialisation rule (shared with the JS mirror)."""
import json
from pathlib import Path

from make_vectors import cases

from videoredact.common.paint import cell_grid
from videoredact.common.plan import materialise

VEC = json.loads(Path(__file__).with_name("materialize_vectors.json").read_text())


def test_vectors_are_current():
    assert VEC == json.loads(json.dumps(cases())), "run tests/golden/make_vectors.py and review the diff"


def test_python_matches_vectors():
    for c in VEC["cases"]:
        for f in c["frames"]:
            assert [list(b) for b in materialise(c["plan"], f["n"], c["motion"])] == f["expect"], (c["name"], f["n"])
    for g in VEC["cell_grids"]:
        assert list(map(list, cell_grid(*g["box"], g["block_px"]))) == g["expect"]
