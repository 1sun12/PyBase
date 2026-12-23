"""Backups: zip files in ``pb_data/backups`` with both databases and the uploaded files (``core/base_backup.go``)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from pybase.core.db import connect
from pybase.tools.validation import ValidationError, length, required

__all__ = ["BackupError", "Backups"]

log = logging.getLogger("pybase.backups")

TEMP_DIR = ".pb_temp_to_delete"  # inside pb_data: a finished file is moved from here, which only works on the same disk
DATABASES = ("data.db", "auxiliary.db")
_NEW_NAME = re.compile(r"[a-z0-9_-]+\.zip", re.ASCII)
_KEY = re.compile(r"@?[a-z0-9_-]+\.zip", re.ASCII)  # only the server itself makes names with an @
MAX_NAME = 150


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

    def new_name(self) -> str:
        app_name = re.sub(r"[^a-z0-9]+", "_", self.app.settings["meta"]["appName"].lower()).strip("_")[:50]
        return "_".join(filter(None, ["pb_backup", app_name, datetime.now(UTC).strftime("%Y%m%d%H%M%S")])) + ".zip"

    def create(self, name: str = "") -> str:
        """Make a backup and return its key. Raises ``ValidationError`` for the name, else ``BackupError``."""
        name = name or self.new_name()
        check_name(name)
        with self.exclusive(name):
            self._check_free(name)  # early; _publish checks again
            try:
                with self.temp() as temp:
                    self._write_zip(temp)
                    self._publish(temp / "backup.zip", name)
            except (OSError, sqlite3.Error, zipfile.BadZipFile) as err:
                log.exception("failed to make the backup %s", name)
                raise BackupError(f"Failed to create the backup: {err}") from err
        return name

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
            self.busy = None

    @contextmanager
    def temp(self) -> Iterator[Path]:
        """An empty folder on the disk of ``pb_data``, deleted at the end."""
        root = self.app.data_dir / TEMP_DIR
        root.mkdir(exist_ok=True)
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
        self.folder.mkdir(exist_ok=True)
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
