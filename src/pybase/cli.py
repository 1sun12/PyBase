"""The `pybase` command."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from pybase import __version__
from pybase.core import records
from pybase.core.app import App
from pybase.core.fields import _EMAIL
from pybase.core.otps import create_otp, new_code
from pybase.core.record import Record

SUPERUSERS = "_superusers"


class AppFileError(Exception):
    """The app file can't be used. Errors raised by the file itself keep their traceback."""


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


def superuser_otp(app: App, email: str) -> tuple[str, str, int]:
    """A one-time code for a superuser, for when the mail server doesn't work (``cmd/superuser.go``)."""
    rec = records.find_by_unique_field(app, app.find_collection(SUPERUSERS), "email", email)
    if rec is None:
        raise ValueError(f'superuser with email "{email}" doesn\'t exist')
    config = rec.collection["options"]["otp"]
    if not config["enabled"]:
        raise ValueError("OTP auth is not enabled for the _superusers collection")
    code = new_code(rec.collection)
    return create_otp(app, rec, code).id, code, config["duration"]


def load_app(path: str | None, data_dir: str | None) -> App:
    """The ``app`` defined in the hooks file (``--app``, else ``./main.py`` if present), or a new one."""
    file = Path(path or "main.py")
    app = None
    if path or file.exists():
        spec = importlib.util.spec_from_file_location("main", file)
        if spec is None or spec.loader is None:
            raise AppFileError(f"can't load {file}")
        module = importlib.util.module_from_spec(spec)
        sys.modules["main"] = module
        sys.path.insert(0, str(file.resolve().parent))  # as with `python main.py`
        spec.loader.exec_module(module)
        app = getattr(module, "app", None)
        if not isinstance(app, App):
            raise AppFileError(f"{file} has no `app`: add app = PyBase()")
    if app is None:
        from pybase import PyBase

        app = PyBase(data_dir or "pb_data")
    elif data_dir:
        app.data_dir = Path(data_dir)
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pybase", description="PyBase: a backend you extend in Python.")
    parser.add_argument("--version", action="version", version=f"pybase {__version__}")
    parser.add_argument("--dir", help="the data directory (default: pb_data)")
    commands = parser.add_subparsers(dest="command")
    # --dir works before or after the subcommand, like a global flag
    data = argparse.ArgumentParser(add_help=False)
    data.add_argument("--dir", default=argparse.SUPPRESS, help="the data directory (default: pb_data)")
    data.add_argument("--app", help="the Python file that defines `app` and its hooks (default: ./main.py if it exists)")
    serve = commands.add_parser("serve", help="start the web server", parents=[data])
    serve.add_argument("--http", default="127.0.0.1:8090", help="host:port to listen on (default: 127.0.0.1:8090)")
    superuser = commands.add_parser("superuser", help="manage superusers").add_subparsers(dest="action")
    upsert = superuser.add_parser("upsert", help="create, or update if the email exists, a single superuser", parents=[data])
    upsert.add_argument("email")
    upsert.add_argument("password")
    otp = superuser.add_parser("otp", help="create a one-time code for a superuser", parents=[data])
    otp.add_argument("email")
    args = parser.parse_args(argv)

    if args.command == "serve":
        from pybase.apis.serve import serve as run_server

        try:
            app = load_app(args.app, args.dir)
        except AppFileError as err:
            print(f"Error: {err}", file=sys.stderr)
            return 1
        run_server(app, getattr(app, "router", None), args.http)
        return 0
    if args.command == "superuser" and args.action:
        try:
            app = load_app(args.app, args.dir)
        except ValueError as err:
            print(f"Error: {err}", file=sys.stderr)
            return 1
        app.bootstrap()
        try:
            if args.action == "otp":
                otp_id, code, seconds = superuser_otp(app, args.email)
                print(f'Successfully created OTP for superuser "{args.email}":\n├─ Id:    {otp_id}\n├─ Pass:  {code}\n└─ Valid: {seconds}s')
                return 0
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
