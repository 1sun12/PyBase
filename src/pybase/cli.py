"""The `pybase` command."""

import argparse

from pybase import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pybase", description="PyBase: a backend you extend in Python.")
    parser.add_argument("--version", action="version", version=f"pybase {__version__}")
    parser.parse_args(argv)
    parser.print_help()  # subcommands (serve, superuser) arrive in later milestones
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
