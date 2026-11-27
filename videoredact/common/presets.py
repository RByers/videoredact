"""Speed/quality presets, detection classes, model registry and default geometry (ARCHITECTURE §6).

Cadence numbers: run a detector pass on frame n when n % every == 0 (0 = never). Frames at a shot cut, the 2
after it, and frames with global motion > full_set_motion_px run every enabled pass of the preset.
Timings in comments are PRC per-op measurements at 1080p on the M1 (ms/frame) and are [A] for the mix.
"""
from __future__ import annotations

from ..contracts.models import ClassGeometry, RenderParams, Settings

MODELS = {   # id -> file in models/, sha256 (also in scripts/deps.lock), licence id in licenses.json
    "scrfd10g": {"file": "scrfd_10g_bnkps.onnx", "license": "insightface-noncommercial",
                 "sha256": "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91"},
    "rtmo_m": {"file": "rtmo-m_16xb16-600e_body7-640x640-39e78cc4_20231211.onnx", "license": "Apache-2.0",
               "sha256": "750d872151ff4652f02c738efc3a547e112ce9b688fe920bc17f948e8c3afdac"},
    "yunet": {"file": "face_detection_yunet_2023mar.onnx", "license": "MIT",
              "sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"},
    "plate_yolov9t": {"file": "yolo-v9-t-640-license-plates-end2end.onnx", "license": "MIT",
                      "sha256": "c3c1026ca7d0585dd88084d68182dd897113712fa734ae1557ca70174440c076"},
    "sface": {"file": "face_recognition_sface_2021dec.onnx", "license": "Apache-2.0",
              "sha256": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"},
}

# Detection passes per preset. face = SCRFD-10G (CoreML EP, Neural Engine): full = whole frame (letterboxed 640),
# tiles = 640 px tiles 25% overlap, up2 = 320 px tiles upscaled 2x. head = RTMO-m -> keypoint head boxes.
PRESETS: dict[str, dict] = {
    "fast": {
        "label": "Fast", "description": "Large/medium faces; head fallback (if on) full frame only. ~0.03 s per 1080p frame (~1 machine-min per video-min) [M].",
        "face": {"full_every": 1, "tiles_every": 3, "up2_every": 0},            # 56 + 497/3
        "head": {"default_on": False, "full_every": 2, "tiles_every": 0},       # only if turned on
        "plate": {"full_every": 3, "tiles_every": 3},
        "text": {"every": 15},
        "full_set_motion_px": 16.0,
        "stagger": True, "skip_static": True, "lanes": 2,
    },
    "balanced": {
        "label": "Balanced (default)", "description": "Small faces via tiles. ~0.05 s per 1080p frame (~2 machine-min per video-min; ~4 with head fallback) [M].",
        "face": {"full_every": 1, "tiles_every": 2, "up2_every": 6},            # 56 + 497/2 + 2x tiles staggered /6 (P13)
        "head": {"default_on": False, "full_every": 2, "tiles_every": 6},       # 132/2 + 1170/6; only if turned on
        "plate": {"full_every": 1, "tiles_every": 3},
        "text": {"every": 10},
        "full_set_motion_px": 8.0,
        "stagger": True, "skip_static": True, "lanes": 2,
    },
    "thorough": {
        "label": "Thorough", "description": "Tiny faces (2x tiles); head fallback (if on) runs on tiles. ~0.09 s per 1080p frame (~3 machine-min per video-min; ~7 with head fallback) [M].",
        "face": {"full_every": 1, "tiles_every": 1, "up2_every": 2},            # 56 + 497 + ~2000/2 (P13)
        "head": {"default_on": False, "full_every": 1, "tiles_every": 3},       # 132 + 1170/3; only if turned on
        "plate": {"full_every": 1, "tiles_every": 1},
        "text": {"every": 5},
        "full_set_motion_px": 8.0,
        "stagger": True, "skip_static": False, "lanes": 2,
    },
}
FACE_STORE_THRESHOLD = 0.1           # candidates kept for the "possible face" layer
HEAD_PERSON_THRESHOLD = 0.3          # stored
HEAD_APPLY_THRESHOLD = 0.5           # becomes a redaction object (RTMO person scores are high on distant bodies)
PLATE_THRESHOLD = 0.25
VALIDATOR = {"model": "yunet", "threshold": 0.2, "full_every": 1, "tiles_every": 2, "independent": True}

# Classes offered in the settings screen.
CLASS_CATALOG = [
    {"id": "face", "label": "Faces", "default": True, "experimental": False, "manual_only": False,
     "route": "SCRFD-10G multi-scale; RTMO-m head boxes as optional recall fallback (off by default)"},
    {"id": "plate", "label": "Licence plates", "default": False, "experimental": True, "manual_only": False,
     "route": "YOLOv9-t licence-plate ONNX (recall not yet measured)"},
    {"id": "text", "label": "Text / documents", "default": False, "experimental": True, "manual_only": False,
     "route": "Apple Vision text-rectangle detector (macOS built in)"},
    {"id": "screen", "label": "Screens / monitors", "default": False, "experimental": True, "manual_only": True,
     "route": "manual region brush only (follow scene / follow object)"},
]

GEOMETRY = {   # undilated box -> materialised margins (CONTRACTS §5.2)
    "face": {"margin_pct": 0.25, "margin_up_pct": 0.15, "min_margin_px": 8.0},
    "head": {"margin_pct": 0.10, "margin_up_pct": 0.0, "min_margin_px": 8.0},
    "plate": {"margin_pct": 0.15, "margin_up_pct": 0.0, "min_margin_px": 8.0},
    "text": {"margin_pct": 0.10, "margin_up_pct": 0.0, "min_margin_px": 8.0},
    "region": {"margin_pct": 0.0, "margin_up_pct": 0.0, "min_margin_px": 8.0},
}


def head_fallback(settings: Settings) -> bool:
    face = settings.classes.get("face")
    if face is None or not face.enabled:
        return False
    if face.head_fallback is not None:
        return face.head_fallback
    return bool(PRESETS[settings.preset]["head"]["default_on"])


def stage_enabled(settings: Settings, stage: str) -> bool:
    """Decision 11: detect off skips detect + track; motion off skips motion. Skipped stages cost 0 and are
    created in state "skipped" (a satisfied dependency)."""
    if stage in ("detect", "track"):
        return settings.detect.enabled
    if stage == "motion":
        return settings.motion.enabled
    return True


def class_enabled(settings: Settings, cls: str) -> bool:
    c = settings.classes.get(cls)
    return bool(c and c.enabled)


def block_px_for(block_pct: float, width: int, height: int) -> int:
    """Pixelation cell size in luma pixels: block_pct % of the frame's shorter side (so the mosaic looks the same at
    720p, 1080p and 4K, portrait or landscape), at least 4."""
    return max(4, round(min(width, height) * block_pct / 100))


def default_render_params(settings: Settings, width: int, height: int) -> RenderParams:
    return RenderParams(style=settings.style, block_px=block_px_for(settings.block_pct, width, height),
                        margin_scale=settings.margin_scale,
                        classes={k: ClassGeometry(**v) for k, v in GEOMETRY.items()})


def presets_public() -> dict:
    """Body of GET /api/presets."""
    return {"presets": {k: {"label": v["label"], "description": v["description"],
                            "head_fallback_default": v["head"]["default_on"]} for k, v in PRESETS.items()},
            "classes": CLASS_CATALOG, "defaults": Settings().model_dump(mode="json", by_alias=True)}
