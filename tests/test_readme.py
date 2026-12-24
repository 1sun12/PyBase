"""The README is also the PyPI page, where relative links and anchors don't work."""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
REPO = "https://github.com/1sun12/PyBase"
IMAGES = "https://raw.githubusercontent.com/1sun12/PyBase/main/"


def test_links_work_outside_github():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'(?:href|src)="([^"]+)"', text)
    assert links and [link for link in links if not link.startswith("https://")] == []
    mine = (f"{REPO}/blob/main/", IMAGES)
    files = [link.removeprefix(mine[0]).removeprefix(mine[1]).split("#")[0] for link in links if link.startswith(mine)]
    assert files and [f for f in files if not (ROOT / f).is_file()] == []
