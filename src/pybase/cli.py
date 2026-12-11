"""The `pybase` command."""

from __future__ import annotations

import argparse
import sys

from pybase import __version__
from pybase.core import records
from pybase.core.app import App
from pybase.core.fields import _EMAIL
from pybase.core.record import Record

SUPERUSERS = "_superusers"


def superuser_upsert(app: App, email: str, password: str) -> Record:
    """Create the superuser with ``email``, or update its password if it exists (``cmd/superuser.go``)."""
    if not email or not _EMAIL.match(email):
        raise ValueError("missing or invalid email address")
    col = app.find_collection(SUPERUSERS)
    rec = records.find_by_unique_field(app, col, "email", email) or Record(col)
    rec.set("email", email)
    rec.set("password", password)
    try:
        app.save(rec)
    except Exception as err:
        raise ValueError(f"failed to upsert superuser account: {err}") from err
    return rec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pybase", description="PyBase: a backend you extend in Python.")
    parser.add_argument("--version", action="version", version=f"pybase {__version__}")
    parser.add_argument("--dir", default="pb_data", help="the data directory (default: pb_data)")
    commands = parser.add_subparsers(dest="command")
    superuser = commands.add_parser("superuser", help="manage superusers").add_subparsers(dest="action")
    upsert = superuser.add_parser("upsert", help="create, or update if the email exists, a single superuser")
    upsert.add_argument("email")
    upsert.add_argument("password")
    args = parser.parse_args(argv)

    if args.command == "superuser" and args.action == "upsert":
        app = App(args.dir)
        app.bootstrap()
        try:
            rec = superuser_upsert(app, args.email, args.password)
        except ValueError as err:
            print(f"Error: {err}", file=sys.stderr)
            return 1
        finally:
            app.close()
        print(f'Successfully saved superuser "{rec.get("email")}"!')
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
