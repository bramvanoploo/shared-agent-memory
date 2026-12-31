"""The README inlines docker-compose.example.yml so readers can copy it; fail loudly if the copy drifts."""

import re
from pathlib import Path


def test_readme_compose_block_matches_compose_file():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text()
    m = re.search(
        r"<!-- keep in sync with docker-compose\.example\.yml -->\n```yaml\n(.*?)```",
        readme,
        re.S,
    )
    assert m, "README lost the inlined docker-compose.example.yml block (sync marker or yaml fence missing)"
    assert (
        m.group(1) == (root / "docker-compose.example.yml").read_text()
    ), "README compose block drifted from docker-compose.example.yml"
