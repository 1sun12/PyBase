"""Backups: zip files in ``pb_data/backups`` with both databases and the uploaded files (``core/base_backup.go``).

A restore replaces the data between two runs of the server, in the same process:

1. ``restore`` unpacks and checks the backup next to the data, then stops the server.
2. ``swap`` moves the data to ``.pb_restore/old`` and the backup's data in its place, and the process runs itself again.
3. ``resume`` finds that at the start. ``keep`` deletes the old data once the start worked, ``give_up`` brings it back.

``.pb_restore/state`` says how far it got, so a crash or a power cut at any point is repaired by the next start.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import threading
import zipfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from pybase.core.db import connect
from pybase.core.logs import MIN_FREE
from pybase.tools.validation import ValidationError, length, required

__all__ = ["BackupError", "Backups"]

log = logging.getLogger("pybase.backups")

TEMP_DIR = ".pb_temp_to_delete"  # inside pb_data: a finished file is moved from here, which only works on the same disk
DATABASES = ("data.db", "auxiliary.db")
RESTORE_DIR = ".pb_restore"  # inside pb_data
FAILED = "PYBASE_RESTORE_FAILED"  # an environment variable: why the last start brought the old data back
_DATA = ("data.db", "data.db-wal", "data.db-shm", "storage")
_LOGS = ("auxiliary.db", "auxiliary.db-wal", "auxiliary.db-shm")
_NEW_NAME = re.compile(r"[a-z0-9_-]+\.zip", re.ASCII)
_KEY = re.compile(r"@?[a-z0-9_-]+\.zip", re.ASCII)  # only the server itself makes names with an @
MAX_NAME = 150
AUTO_PREFIX = "@auto_pb_backup_"  # scheduled backups; the @ keeps other backups out of the pruning


class BackupError(Exception):
    """A backup can't be made, used or deleted. The message is for the superuser who asked."""


def check_name(name: str) -> None:
    """Raises ``ValidationError`` for a name that a new backup can't have."""
    required(name)
    length(name, 1, MAX_NAME)
    if not _NEW_NAME.fullmatch(name):
        raise ValidationError("validation_match_invalid", "must be in a valid format")


class Backups:
    """``app.backups``. One backup at a time; other requests go on while it's made."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.busy: str | None = None  # the backup that is being made
        self.held: Path | None = None  # deleted uploads are moved here instead, while a backup is made
        self.stop_server: Callable[[], None] | None = None  # set by serve(), if it can start again
        self.on_trial = False  # this start is the first one with restored data
        self._pending: Path | None = None  # the unpacked backup, once the server is about to stop for it
        self._failure = ""
        self._lock = threading.Lock()  # for `busy`, and for giving a finished file its name

    @property
    def folder(self) -> Path:
        return self.app.data_dir / "backups"

    def path(self, key: str) -> Path | None:
        """The file of a backup, or ``None``. A key can't lead anywhere else."""
        if len(key) > MAX_NAME or not _KEY.fullmatch(key):
            return None
        path = self.folder / key
        return path if path.is_file() else None

    def list(self) -> list[dict[str, Any]]:
        """``key``, ``size`` and ``modified`` of every backup, by key."""
        found = []
        for path in sorted(self.folder.iterdir()) if self.folder.is_dir() else []:
            try:
                if self.path(path.name):
                    stat = path.stat()
                    at = datetime.fromtimestamp(stat.st_mtime, UTC)
                    modified = at.strftime("%Y-%m-%d %H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"
                    found.append({"key": path.name, "size": stat.st_size, "modified": modified})
            except FileNotFoundError:  # deleted at this moment
                pass
        return found

    def new_name(self, prefix: str = "pb_backup") -> str:
        app_name = re.sub(r"[^a-z0-9]+", "_", self.app.settings["meta"]["appName"].lower()).strip("_")[:50]
        return "_".join(filter(None, [prefix, app_name, datetime.now(UTC).strftime("%Y%m%d%H%M%S")])) + ".zip"

    def create(self, name: str = "") -> str:
        """Make a backup and return its key. Raises ``ValidationError`` for the name, else ``BackupError``."""
        name = name or self.new_name()
        check_name(name)
        self._make(name)
        return name

    def create_auto(self, keep: int) -> str:
        """Make a scheduled backup, then delete the scheduled ones beyond the newest ``keep`` (0 keeps all). Raises like ``create``."""
        name = self.new_name(AUTO_PREFIX.rstrip("_"))
        self._make(name)
        older = [b for b in self.list() if b["key"].startswith(AUTO_PREFIX) and b["key"] != name]
        older.sort(key=lambda b: (b["modified"], b["key"]), reverse=True)
        for backup in older[keep - 1 :] if keep else []:
            try:
                self.delete(backup["key"])
            except BackupError as err:
                log.warning("can't delete the old backup %s: %s", backup["key"], err)
        return name

    def _make(self, name: str) -> None:
        with self.exclusive(name):
            self._check_free(name)  # early; _publish checks again
            try:
                self._check_room()
                with self.temp() as temp:
                    self._write_zip(temp)
                    self._publish(temp / "backup.zip", name)
            except (OSError, sqlite3.Error, zipfile.BadZipFile) as err:
                log.exception("failed to make the backup %s", name)
                raise BackupError(f"Failed to create the backup: {err}") from err

    def _check_room(self) -> None:
        """Refuse a backup that could fill the disk: until it ends, no record could be saved."""
        databases = sum(f.stat().st_size for f in (self.app.data_dir / name for name in (*_DATA[:2], *_LOGS[:2])) if f.is_file())
        files = 0
        for folder, _, names in self.app.storage.root.walk(follow_symlinks=True):
            for name in names:
                with suppress(FileNotFoundError):  # deleted at this moment
                    files += (folder / name).stat().st_size
        # first a copy of the databases and the zipped ones, then those and the files. How well they shrink isn't known yet
        needed, free = databases + max(databases, files), shutil.disk_usage(self.app.data_dir).free
        if free - needed < MIN_FREE:
            raise BackupError(f"The backup could need {needed >> 20} MB, but the disk has only {free >> 20} MB left, and {MIN_FREE >> 20} MB of them stay free for new records.")

    def upload(self, stream: BinaryIO, name: str) -> str:
        """Store a zip file as a backup. Raises like ``create``."""
        check_name(name)
        self._check_free(name)
        stream.seek(0)
        if not zipfile.is_zipfile(stream):
            raise ValidationError("validation_invalid_mime_type", "The file must be a zip archive.")
        stream.seek(0)
        try:
            with self.temp() as temp:
                with (temp / "upload.zip").open("wb") as out:
                    shutil.copyfileobj(stream, out, 1 << 20)
                self._publish(temp / "upload.zip", name)
        except OSError as err:
            log.exception("failed to store the backup %s", name)
            raise BackupError(f"Failed to store the backup: {err}") from err
        return name

    def delete(self, key: str) -> None:
        with self._lock:
            if key == self.busy:
                raise BackupError("The backup is currently being used and cannot be deleted.")
            path = self.path(key)
            if path is None:
                raise BackupError("Invalid or already deleted backup file.")
            try:
                path.unlink()
            except OSError as err:
                raise BackupError(f"Failed to delete the backup: {err}") from err

    @contextmanager
    def exclusive(self, key: str) -> Iterator[None]:
        """Only one backup or restore at a time. ``key`` can't be deleted meanwhile."""
        with self._lock:
            if self.busy is not None:
                raise BackupError("Try again later - another backup/restore process has already been started.")
            self.busy = key
        try:
            yield
        finally:
            if self._pending is None:  # else the server stops now
                self.busy = None

    @contextmanager
    def temp(self) -> Iterator[Path]:
        """An empty folder on the disk of ``pb_data``, deleted at the end."""
        root = self.app.data_dir / TEMP_DIR
        root.mkdir(mode=0o700, exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=root))
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def clean(self) -> None:
        """Delete what a crash left behind. Only for the server's start: another process may be using it."""
        shutil.rmtree(self.app.data_dir / TEMP_DIR, ignore_errors=True)

    def _check_free(self, name: str) -> None:
        if (self.folder / name).exists():
            raise ValidationError("validation_backup_name_exists", "The backup file name is invalid or already exists.")

    def _publish(self, file: Path, name: str) -> None:
        with file.open("rb+") as f:
            os.fsync(f.fileno())
        self.folder.mkdir(mode=0o700, exist_ok=True)
        with self._lock:
            self._check_free(name)
            os.replace(file, self.folder / name)

    def _write_zip(self, temp: Path) -> None:
        held = temp / "held"
        held.mkdir()
        self.held = held  # before the databases are copied, so that every file their records name stays
        try:
            for name in DATABASES:
                self._copy_database(name, temp / name)
            # most uploads are compressed already, so only the databases are worth the time
            with zipfile.ZipFile(temp / "backup.zip", "w", compresslevel=1, strict_timestamps=False) as z:
                for name in DATABASES:
                    if (temp / name).exists():
                        z.write(temp / name, name, zipfile.ZIP_DEFLATED)
                        (temp / name).unlink()  # it can be large
                storage, added = self.app.storage.root, set()
                for root in (storage, held):  # held last: a file can move there until the end
                    for folder, _, files in root.walk(follow_symlinks=True):
                        for file in files:
                            name = f"storage/{(folder / file).relative_to(root).as_posix()}"
                            if name in added or file.startswith(".tmp"):  # .tmp: an upload that is still being written
                                continue
                            try:
                                z.write(folder / file, name)
                                added.add(name)
                            except FileNotFoundError:  # moved to `held`
                                pass
        finally:
            self.held = None

    def _copy_database(self, name: str, target: Path) -> None:
        source = self.app.data_dir / name
        if name == "auxiliary.db":
            if self.app.logs is not None:
                self.app.logs.flush()
            if not source.is_file():
                return
        try:
            # all pages in one step: one state of the database, and in WAL mode others can write meanwhile
            with closing(connect(source)) as conn, closing(sqlite3.connect(target)) as copy:
                conn.backup(copy)
        except sqlite3.Error:
            if name == "data.db":
                raise
            log.warning("the logs aren't in the backup, because %s can't be read", source, exc_info=True)
            target.unlink(missing_ok=True)

    # --- restore --------------------------------------------------------------------------

    def restore(self, key: str) -> None:
        """Check and unpack a backup, then stop the server, which starts again with it. Raises ``BackupError``."""
        if sys.platform == "win32":
            raise BackupError("Restoring over the API doesn't work on Windows. Stop the server and unpack the backup by hand.")
        if self.stop_server is None:
            raise BackupError("This server can't restart itself. Stop it and unpack the backup by hand.")
        path = self.path(key)
        if path is None:
            raise BackupError("Missing or invalid backup file.")
        with self.exclusive(key):
            storage = self.app.storage.root
            if storage.is_symlink() or storage.is_mount():
                raise BackupError(f"{storage} is on another disk, so it can't be replaced. Unpack the backup by hand.")
            root = self.app.data_dir / TEMP_DIR
            root.mkdir(mode=0o700, exist_ok=True)
            folder = Path(tempfile.mkdtemp(dir=root))
            try:
                self._unpack(path, folder)
                self._check(folder)
                self._pending = folder
                self.stop_server()
            except Exception as err:  # broken archives raise errors of many kinds
                self._pending = None
                shutil.rmtree(folder, ignore_errors=True)
                if isinstance(err, BackupError):
                    raise
                log.warning("can't restore the backup %s", key, exc_info=True)
                raise BackupError(f"The backup can't be used: {err}") from err

    def _unpack(self, path: Path, target: Path) -> None:
        with zipfile.ZipFile(path) as z:
            wanted, names = [], set()
            for entry in z.infolist():
                name, kind = entry.orig_filename, stat.S_IFMT(entry.external_attr >> 16)
                parts = name.removesuffix("/").split("/")
                if any(p in ("", ".", "..") or "\\" in p or "\0" in p for p in parts) or re.match("[A-Za-z]:", name):
                    raise BackupError(f"The backup has an entry with an unsafe name: {name!r}.")
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise BackupError(f"The backup has an entry that isn't a file: {name!r}.")
                if name in names:
                    raise BackupError(f"The backup has two entries with the same name: {name!r}.")
                if name == "storage":
                    raise BackupError("The backup has a file called storage instead of a folder.")
                names.add(name)
                # other compatible servers add the -wal files, which hold the latest changes, and files that PyBase doesn't have
                if not entry.is_dir() and (parts[0] == "storage" or name.removesuffix("-wal") in DATABASES):
                    wanted.append((entry, target.joinpath(*parts)))
            if "data.db" not in names:
                raise BackupError("The backup has no data.db.")
            if "auxiliary.db" not in names:  # its -wal would change the current logs, which stay
                wanted = [(entry, file) for entry, file in wanted if file.name != "auxiliary.db-wal" or file.parent != target]
            size, free = sum(entry.file_size for entry, _ in wanted), shutil.disk_usage(target).free
            if size > free:
                raise BackupError(f"The backup needs {size} bytes, but the disk has only {free} left.")
            for entry, file in wanted:  # zipfile never reads more than file_size
                file.parent.mkdir(parents=True, exist_ok=True)
                with z.open(entry) as source, file.open("xb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)

    def _check(self, folder: Path) -> None:
        with closing(connect(folder / "data.db")) as conn:
            problem = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
            if problem != "ok":
                raise BackupError(f"The backup's data.db is broken: {problem}")
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = '_collections'").fetchone():  # an empty file passes the check
                raise BackupError("The backup's data.db isn't a PyBase database.")
        logs = folder / "auxiliary.db"
        try:
            if logs.exists():
                with closing(connect(logs)) as conn:
                    if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                        raise sqlite3.DatabaseError("the check failed")
        except sqlite3.Error:
            log.warning("the logs of the backup are broken, so the current ones stay", exc_info=True)
            for name in _LOGS:
                (folder / name).unlink(missing_ok=True)

    @property
    def _restore_dir(self) -> Path:
        return self.app.data_dir / RESTORE_DIR

    def _state(self) -> str:
        try:
            return (self._restore_dir / "state").read_text()
        except FileNotFoundError:
            return ""

    def _set_state(self, state: str) -> None:
        """``moving``: the old data is on its way out (or back). ``filling``: the new data is on its way in.
        ``ready``: it's in place. ``trying``: a server has started with it."""
        os.sync()  # what the last state led to must be on the disk before the next state is (there's no restore on Windows)
        file = self._restore_dir / "state"
        with file.with_suffix(".tmp").open("w") as f:
            f.write(state)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, file)

    def swap(self) -> bool:
        """Put the unpacked backup in place, after the server has stopped. ``False`` if there is none."""
        if self._pending is None:
            return False
        data, base = self.app.data_dir, self._restore_dir
        try:
            shutil.rmtree(base, ignore_errors=True)
            (base / "old").mkdir(parents=True)
            self._set_state("moving")
            new = self._pending.rename(base / "new")
            for name in (*_DATA, *(_LOGS if (new / "auxiliary.db").exists() else ())):
                if (data / name).exists():
                    os.replace(data / name, base / "old" / name)
            self._set_state("filling")
            for path in list(new.iterdir()):
                os.replace(path, data / path.name)
            self._set_state("ready")
        except OSError as err:
            self.give_up(err)
        return True

    def resume(self) -> None:
        """Before the server's start: go on with a restore, or repair one that was cut off."""
        self._failure = os.environ.pop(FAILED, "")
        state = self._state()
        if not state:
            shutil.rmtree(self._restore_dir, ignore_errors=True)  # nothing was moved yet
        elif state == "ready":
            self._set_state("trying")
            self.on_trial = True
        else:
            self.give_up(RuntimeError("the last start with the restored data crashed" if state == "trying" else "it was cut off"))
            self._failure = os.environ.pop(FAILED, "")

    def report(self) -> None:
        """After the start, so that it's in the logs."""
        if self._failure:
            log.error("the backup wasn't restored, the old data is back: %s", self._failure)
            self._failure = ""

    def try_again_later(self) -> None:
        """The first start with the restored data was interrupted by the user, so it says nothing about the data."""
        self._set_state("ready")

    def keep(self) -> None:
        """The start with the restored data worked: delete the old data."""
        if self.on_trial:
            self.on_trial = False
            root = self.app.data_dir / TEMP_DIR
            root.mkdir(mode=0o700, exist_ok=True)
            old = self._restore_dir.rename(Path(tempfile.mkdtemp(dir=root)) / "old")
            log.warning("the server runs with the restored data")
            threading.Thread(target=shutil.rmtree, args=(old, True), daemon=True).start()  # may take long

    def give_up(self, reason: BaseException) -> None:
        """Bring the old data back."""
        log.error("going back to the data from before the restore", exc_info=reason)
        self.on_trial = False
        data, base = self.app.data_dir, self._restore_dir
        old = base / "old"
        if self._state() not in ("", "moving"):  # so everything in place is the new data
            for name in (*_DATA, *(_LOGS if (old / "auxiliary.db").exists() else ())):
                path = data / name
                shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
            self._set_state("moving")
        for path in list(old.iterdir()) if old.exists() else []:
            os.replace(path, data / path.name)
        os.sync()
        shutil.rmtree(base, ignore_errors=True)
        os.environ[FAILED] = f"{type(reason).__name__}: {reason}"
