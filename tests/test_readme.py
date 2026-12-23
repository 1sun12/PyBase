"""The README is also the PyPI page, where relative links and anchors don't work."""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
REPO = "https://github.com/1sun12/PyBase"


def test_links_work_outside_github():
    links = re.findall(r"\]\(([^)\s]+)\)", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert links and [link for link in links if not link.startswith("https://")] == []
    files = [link.removeprefix(f"{REPO}/blob/main/").split("#")[0] for link in links if link.startswith(f"{REPO}/blob/main/")]
    assert files and [f for f in files if not (ROOT / f).is_file()] == []
