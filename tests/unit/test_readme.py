"""docs/LICENSES.md licence table == licenses.json (regenerate with scripts/gen_license_table.py)."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_readme_flags_non_commercial():
    readme = (ROOT / "README.md").read_text()
    assert readme.startswith("# videoredact") and "NON-COMMERCIAL" in readme[:1500]
    assert "docs/LICENSES.md" in readme


def test_license_table_in_sync():
    spec = importlib.util.spec_from_file_location("gen_license_table", ROOT / "scripts" / "gen_license_table.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    doc = (ROOT / "docs" / "LICENSES.md").read_text()
    assert "NON-COMMERCIAL" in doc[:600]
    assert mod.render(doc) == doc, "docs/LICENSES.md licence table is stale: run scripts/gen_license_table.py"
