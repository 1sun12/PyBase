"""The `pybase` command."""

import secrets

from pybase.cli import main
from pybase.core.app import App


def test_superuser_upsert(tmp_path, capsys):
    data = tmp_path / "pb_data"
    email, first, second = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8), secrets.token_hex(8)
    assert main(["--dir", str(data), "superuser", "upsert", email, first]) == 0
    assert main(["--dir", str(data), "superuser", "upsert", email, second]) == 0  # same email: an update
    assert f'Successfully saved superuser "{email}"!' in capsys.readouterr().out
    app = App(data)
    app.bootstrap()
    found = app.records("_superusers").all()
    app.close()
    assert len(found) == 1 and found[0].validate_password(second)


def test_superuser_upsert_errors(tmp_path, capsys):
    args = ["--dir", str(tmp_path / "pb_data"), "superuser", "upsert"]
    assert main([*args, "not-an-email", secrets.token_hex(8)]) == 1
    assert "missing or invalid email address" in capsys.readouterr().err
    assert main([*args, f"{secrets.token_hex(6)}@example.com", "short"]) == 1  # passwords need 8+ characters
    assert "failed to upsert superuser account" in capsys.readouterr().err
