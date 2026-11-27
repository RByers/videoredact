"""Single source for the licence list: licenses.json -> docs/LICENSES.md table and GET /api/licenses."""
from __future__ import annotations

import json
from pathlib import Path

from .paths import REPO_DIR


def load(path: Path | None = None) -> dict:
    return json.loads((path or REPO_DIR / "licenses.json").read_text())


def to_markdown(doc: dict | None = None) -> str:
    doc = doc or load()
    out = [f"**{doc['notice']}**", "", "| Component | Kind | Version | Licence | Non-commercial | Used for | Source |",
           "|---|---|---|---|---|---|---|"]
    for e in doc["entries"]:
        nc = "**yes**" if e["noncommercial"] else ""
        out.append(f"| {e['name']} | {e['kind']} | {e['version']} | {e['license']} | {nc} | {e['use']} | {e['url']} |")
    return "\n".join(out) + "\n"
