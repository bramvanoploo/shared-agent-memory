"""The README inlines compose.yaml so readers can copy it; fail loudly if the copy drifts."""

import re
from pathlib import Path


def test_readme_compose_block_matches_compose_file():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text()
    m = re.search(r"<!-- keep in sync with compose\.yaml -->\n```yaml\n(.*?)```", readme, re.S)
    assert m, "README lost the inlined compose.yaml block (sync marker or yaml fence missing)"
    assert m.group(1) == (root / "compose.yaml").read_text(), "README compose block drifted from compose.yaml"
