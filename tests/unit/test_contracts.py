import json

import pytest
from pydantic import ValidationError

from videoredact.contracts import SCHEMAS, dump, json_schemas, validate_doc, validate_file
from videoredact.contracts.api import CreateBatchRequest, OpsRequest
from videoredact.contracts.models import STAGES, Settings, StageState, derive_status


def test_settings_defaults_match_decisions():
    s = Settings()
    assert s.preset == "balanced" and s.style == "pixelate" and s.block_pct == 3.0 and s.audio == "keep"
    assert s.classes["face"].enabled and not s.classes["plate"].enabled and not s.classes["text"].enabled
    d = dump(s)
    assert d["schema"] == "videoredact.settings/1" and "schema_" not in d
    assert Settings.model_validate(d) == s


def test_block_size_scales_with_resolution_and_legacy_block_px_migrates():
    from videoredact.common.presets import block_px_for, default_render_params
    s = Settings()
    assert [default_render_params(s, w, h).block_px for w, h in
            ((1280, 720), (1920, 1080), (1080, 1920), (3840, 2160))] == [22, 32, 32, 65]
    assert block_px_for(0.5, 320, 240) == 4                       # floor
    assert Settings.model_validate({"block_px": 64}).block_pct == 5.9   # old absolute px read as px at 1080p
    assert "block_px" not in dump(Settings.model_validate({"block_px": 64, "block_pct": 2.0}))


def test_extra_fields_rejected():
    with pytest.raises(ValidationError):
        Settings.model_validate({"schema": "videoredact.settings/1", "bogus": 1})


def test_all_schemas_export():
    js = json_schemas()
    assert set(js) == set(SCHEMAS)
    assert all("properties" in v for v in js.values())


def _stages(**kw):
    st = {s: StageState() for s in STAGES}
    for k, v in kw.items():
        st[k] = StageState(state=v)
    return st


@pytest.mark.parametrize("kw,verify_pass,want", [
    ({}, None, "queued"),
    ({"ingest": "done"}, None, "processing"),
    ({"ingest": "done", "motion": "running"}, None, "processing"),
    ({s: "done" for s in ("ingest", "motion", "detect", "track", "plan")}, None, "review"),
    ({**{s: "done" for s in ("ingest", "motion", "detect", "track", "plan")}, "render": "queued"}, None, "rendering"),
    ({**{s: "done" for s in ("ingest", "motion", "detect", "track", "plan", "render")}, "verify": "running"}, None,
     "rendering"),
    ({**{s: "done" for s in STAGES[:7]}}, True, "verified"),
    ({**{s: "done" for s in STAGES[:7]}}, False, "review"),
    ({s: "done" for s in STAGES}, True, "exported"),
    ({"ingest": "done", "detect": "failed"}, None, "failed"),
    ({"ingest": "cancelled"}, None, "cancelled"),
    ({"ingest": "done", "motion": "skipped", "detect": "skipped", "track": "skipped", "plan": "done"}, None, "review"),
])
def test_derive_status(kw, verify_pass, want):
    assert derive_status(_stages(**kw), verify_pass) == want


def test_api_bodies():
    b = CreateBatchRequest(paths=["/Volumes/X/a.mp4"], settings=Settings())
    assert b.start
    o = OpsRequest.model_validate({"base_rev": 3, "ops": [{"op": "set", "id": "t1", "enabled": False},
                                                         {"op": "key", "id": "t1", "key": [5, 1, 2, 3, 4, "manual", 0]}]})
    assert o.ops[0].op == "set" and o.ops[1].key[5] == "manual"
    with pytest.raises(ValidationError):
        OpsRequest.model_validate({"base_rev": 0, "ops": [{"op": "key", "id": "t1", "key": [5, 1, 2, 3, 4, "interp", 0]}]})


def test_fixture_documents_validate(fixture_job):
    j = fixture_job
    for p in (j.job_json, j.index, j.motion, j.detect_meta, j.tracks, j.plan, j.review, j.review_state,
              j.render_meta, j.verify_report, j.root.parent.parent / "batches" / "b_fixture.json"):
        validate_file(p)
    plan = json.loads(j.plan.read_text())
    plan["objects"][0]["keys"][0][5] = "bogus"
    with pytest.raises(ValidationError):
        validate_doc(plan)
