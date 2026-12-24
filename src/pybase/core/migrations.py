"""Migration runner.

Applied migrations are recorded by file name in ``_migrations(file, applied)``, where
``applied`` is a Unix time in microseconds. Each migration runs in its own transaction.

``run()`` applies PyBase's own migrations. ``up()``, ``down()`` and ``create()`` work with the
files in ``app.migrations_dir``, which have an ``up(app)`` and usually a ``down(app)``.
"""

from __future__ import annotations

import importlib.util
import inspect
import pprint
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pybase.core import collection as C
from pybase.core.db import DB

if TYPE_CHECKING:
    from pybase.core.app import App

__all__ = ["Migration", "MigrationError", "applied", "create", "down", "run", "snapshot", "up"]

Migration = tuple[str, Callable[[sqlite3.Connection], None]]


def applied(tx: sqlite3.Connection) -> set[str]:
    """Names of the migrations already applied. Creates ``_migrations`` if needed."""
    tx.execute("CREATE TABLE IF NOT EXISTS `_migrations` (file VARCHAR(255) PRIMARY KEY NOT NULL, applied INTEGER NOT NULL)")
    return {row[0] for row in tx.execute("SELECT file FROM `_migrations`")}


def run(db: DB, migrations: Sequence[Migration]) -> list[str]:
    """Apply the migrations that haven't run yet, in order. Returns the names that ran."""
    with db.write() as tx:
        done = applied(tx)
    ran = []
    for name, up in migrations:
        if name in done:
            continue
        with db.write() as tx:
            up(tx)
            tx.execute("INSERT INTO `_migrations` (file, applied) VALUES (?, ?)", (name, time.time_ns() // 1000))
        ran.append(name)
    return ran


OWN = "pybase_"  # how the names of PyBase's own .py migrations start

TEMPLATE = '''def up(app):
    pass


# Undoes up(). Delete this function if that isn't possible.
def down(app):
    pass
'''


SNAPSHOT = '''# The collections as they were when this file was made. Collections and fields that are missing here stay as they are.
# There is no down(app), because an import can't be undone. Secrets, OAuth2 providers and system collections aren't in this file.
COLLECTIONS = {}


def up(app):
    app.import_collections(COLLECTIONS)
'''


class MigrationError(Exception):
    """A migration file can't be run or undone. ``__cause__`` is the error raised by the file, if there is one."""


def create(folder: Path, name: str, text: str = TEMPLATE) -> Path:
    """Write a migration file called ``<time>_<name>.py``, by default an empty one."""
    slug = re.sub(r"\W+", "_", name).strip("_")
    if not slug:
        raise MigrationError("the name needs at least one letter or digit")
    folder.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    while any(folder.glob(f"{stamp}_*")):  # files made in the same second keep their order
        stamp += 1
    file = folder / f"{stamp}_{slug}.py"
    file.write_text(text, encoding="utf-8")
    return file


def snapshot(app: App) -> Path:
    """Write a migration file that imports the collections as they are now. This data folder has them, so here it counts as run."""
    db: DB = app.db  # pyright: ignore[reportAssignmentType]
    items = []
    for col in C.find_all(db.reader()):
        if col["system"]:  # each server has its own: the two-step login of its superusers must not change with a file
            continue
        item = C.to_json(col)  # without the secrets
        del item["created"], item["updated"]
        item.get("oauth2", {}).pop("providers", None)  # each server has its own client ids and redirect URLs
        items.append(item)
    # Python's own notation: a query or a text with quotes or backslashes can't break the file
    file = create(app.migrations_dir, "collections_snapshot", SNAPSHOT.format(pprint.pformat(items, width=120, sort_dicts=False)))
    # else the next start here would undo what changed after this moment
    with db.write() as tx:
        applied(tx)
        tx.execute("INSERT INTO `_migrations` (file, applied) VALUES (?, ?)", (file.name, time.time_ns() // 1000))
    return file


def up(app: App) -> list[str]:
    """Run the new files in ``app.migrations_dir``, sorted by name. Returns the names that ran."""
    db: DB = app.db  # pyright: ignore[reportAssignmentType]
    files = sorted(f for f in app.migrations_dir.glob("*.py") if not f.name.startswith(("_", ".")))
    with db.write() as tx:
        done = applied(tx)
    ran = []
    for file in files:
        if file.name.startswith(OWN):  # it could count as applied without ever running
            raise MigrationError(f'{file}: names that start with "{OWN}" are reserved, rename the file')
        if file.name in done:
            continue

        def step(tx: sqlite3.Connection, file: Path = file) -> None:
            _function(file, "up")(app)

        try:
            run(db, [(file.name, step)])
        except Exception as err:
            raise _failed(db, file, err, undoing=False) from err
        print(f"Applied {file.name}", flush=True)
        ran.append(file.name)
    return ran


def down(app: App, count: int = 1) -> list[str]:
    """Undo the last ``count`` files, newest first. Checks that all of them can be undone before it starts."""
    db: DB = app.db  # pyright: ignore[reportAssignmentType]
    rows = db.reader().execute("SELECT file FROM `_migrations` ORDER BY rowid DESC")
    # .go and .js files come from other compatible servers
    names = [name for (name,) in rows if name.endswith(".py") and not name.startswith(OWN)][:count]
    steps = []
    for name in names:
        file = app.migrations_dir / name
        if not file.is_file():
            raise MigrationError(f"can't undo {name}: {file} doesn't exist")
        try:
            steps.append((file, _function(file, "down")))
        except MigrationError:
            raise
        except Exception as err:
            raise MigrationError(f"can't undo {name}: the file can't be loaded") from err
    for file, undo in steps:
        try:
            with db.write() as tx:
                undo(app)
                tx.execute("DELETE FROM `_migrations` WHERE file = ?", (file.name,))
        except Exception as err:
            raise _failed(db, file, err, undoing=True) from err
        print(f"Undone {file.name}", flush=True)
    return names


def _function(file: Path, name: str) -> Callable[[App], Any]:
    """The ``up`` or ``down`` of a migration file."""
    spec = importlib.util.spec_from_file_location(file.stem, file)
    if spec is None or spec.loader is None:
        raise MigrationError(f"can't load {file}")
    module = sys.modules[file.stem] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function = getattr(module, name, None)
    if not callable(function):
        raise MigrationError(f"{file} has no {name}(app)")
    if inspect.iscoroutinefunction(function):  # calling it would do nothing
        raise MigrationError(f"{file}: {name}(app) must be a plain function, not async")
    return function


def _failed(db: DB, file: Path, err: Exception, undoing: bool) -> MigrationError:
    if isinstance(err, MigrationError):
        return err
    recorded = db.reader().execute("SELECT 1 FROM `_migrations` WHERE file = ?", (file.name,)).fetchone() is not None
    if recorded != undoing:  # e.g. an after-success hook, which runs once the changes are saved
        return MigrationError(f"{file} was {'undone' if undoing else 'applied'}, but a hook failed after that: {err!r}")
    return MigrationError(f"{file} failed, and its changes were rolled back: {err!r}")
