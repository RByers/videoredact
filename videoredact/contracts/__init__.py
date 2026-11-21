"""Frozen contracts: pydantic models + JSON helpers. See docs/CONTRACTS.md."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from .models import *  # noqa: F401,F403
from .models import (BatchDoc, Calibration, DetectMeta, Estimate, ExportManifest, IndexDoc, JobDoc, MotionDoc,
                     PlanDoc, ProgressDoc, RenderMeta, ReviewDoc, ReviewState, Settings, TracksDoc, VerifyReport)

M = TypeVar("M", bound=BaseModel)

# schema id -> model, for validate_file()
SCHEMAS: dict[str, type[BaseModel]] = {
    "videoredact.settings/1": Settings, "videoredact.job/1": JobDoc, "videoredact.batch/1": BatchDoc,
    "videoredact.progress/1": ProgressDoc, "videoredact.index/1": IndexDoc, "videoredact.motion/1": MotionDoc,
    "videoredact.detect/1": DetectMeta, "videoredact.tracks/1": TracksDoc, "videoredact.plan/1": PlanDoc,
    "videoredact.review/1": ReviewDoc, "videoredact.review_state/1": ReviewState,
    "videoredact.render/1": RenderMeta, "videoredact.verify/1": VerifyReport,
    "videoredact.export/1": ExportManifest, "videoredact.calibration/1": Calibration,
    "videoredact.estimate/1": Estimate,
}


def dump(m: BaseModel) -> dict[str, Any]:
    """Model -> JSON-ready dict with the on-disk key names ("schema", not "schema_")."""
    return m.model_dump(mode="json", by_alias=True)


def load(model: type[M], data: Any) -> M:
    return model.model_validate(data)


def validate_doc(data: dict) -> BaseModel:
    """Validate any document by its "schema" field; raises KeyError / pydantic.ValidationError."""
    return SCHEMAS[data["schema"]].model_validate(data)


def validate_file(path: str | Path) -> BaseModel:
    return validate_doc(json.loads(Path(path).read_text()))


def json_schemas() -> dict[str, dict]:
    """JSON Schema for every document (python -m videoredact schemas)."""
    return {k: v.model_json_schema(by_alias=True) for k, v in SCHEMAS.items()}
