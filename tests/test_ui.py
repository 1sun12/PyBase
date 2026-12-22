"""The files of the dashboard and their headers."""

import re
from pathlib import Path

import pytest

import pybase

FILES = sorted((Path(pybase.__file__).parent / "ui").iterdir())


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_files_are_served_with_a_strict_policy(client, file):
    r = client.get(f"/_/{file.name}")
    assert r.status_code == 200 and r.content == file.read_bytes()
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


def test_modules_import_files_that_exist_and_never_insert_html():
    names = {f.name for f in FILES}
    for file in FILES:
        text = file.read_text()
        assert set(re.findall(r'from "\./([^"]+)"', text)) <= names
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|setHTMLUnsafe|createContextualFragment|document\.write|\beval\(", text), file.name
