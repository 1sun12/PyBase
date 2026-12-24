"""File storage on local disk (``tools/filesystem``): names, content types, thumbnails.

Files live under ``pb_data/storage/{collectionId}/{recordId}/{name}``. Each has a ``.attrs`` JSON
file next to it with its content type, in the layout other compatible servers read.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, BinaryIO

from pybase.tools.security import random_string

__all__ = ["DiskFull", "File", "LocalStorage", "close_to_others", "detect_type", "file_name", "normalize_name"]

log = logging.getLogger("pybase.files")

_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
THUMB_SIZE = re.compile(r"(\d+)x(\d+)([tbf]?)")
MIN_FREE = 200 << 20  # bytes on the disk that are left for data.db: anyone can cause logs, and often uploads
MAX_THUMB_PIXELS = 25_000_000  # decoded source and result; they need up to 10 bytes each
MAX_WEBP_PIXELS = 12_500_000  # a WebP needs up to 20 bytes each. A photo of 4032x3024 still fits
MAX_JPEG_PIXELS = 50_000_000  # a JPEG can be decoded at a half, a quarter or an eighth of its size
# one thread for all thumbs: they need much memory, and C libraries keep some of it for every thread that has used them
_thumb_thread = ThreadPoolExecutor(1, "pybase-thumb")

# --- content types ---------------------------------------------------------------------------

_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"), (b"\x00\x00\x01\x00", "image/x-icon"), (b"II*\x00", "image/tiff"), (b"MM\x00*", "image/tiff"),
    (b"%PDF-", "application/pdf"), (b"\x1f\x8b", "application/gzip"), (b"7z\xbc\xaf\x27\x1c", "application/x-7z-compressed"),
    (b"\x1aE\xdf\xa3", "video/webm"), (b"OggS", "application/ogg"), (b"fLaC", "audio/flac"), (b"ID3", "audio/mpeg"),
    (b"\xff\xfb", "audio/mpeg"), (b"\xff\xf3", "audio/mpeg"), (b"MThd", "audio/midi"),
)  # fmt: skip
_RIFF = {b"WEBP": "image/webp", b"WAVE": "audio/wav", b"AVI ": "video/x-msvideo"}
_OFFICE = {
    "word/": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xl/": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt/": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
# Plain text has no signature, so the extension picks the subtype. None of these is ever shown inline.
_TEXT = {".csv": "text/csv", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
         ".xml": "text/xml", ".rtf": "text/rtf"}  # fmt: skip
# Served by extension whatever was detected, because browsers need the exact type. None is shown inline either.
_BY_EXTENSION = {".svg": "image/svg+xml", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript",
                 ".docx": _OFFICE["word/"], ".xlsx": _OFFICE["xl/"], ".pptx": _OFFICE["ppt/"]}  # fmt: skip
_EXTENSIONS = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp", "image/bmp": ".bmp", "image/svg+xml": ".svg",
    "application/pdf": ".pdf", "application/zip": ".zip", "application/gzip": ".gz", "video/mp4": ".mp4", "video/webm": ".webm",
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "text/html": ".html", "text/plain": ".txt",
}  # fmt: skip


def detect_type(stream: BinaryIO, name: str = "") -> str:
    """The content type, from the content itself. Never from what the client claims.

    shortcut: knows the common formats only; anything else is application/octet-stream.
    """
    stream.seek(0)
    head = stream.read(4096)
    stream.seek(0)
    for magic, mime in _MAGIC:
        if head.startswith(magic):
            return mime
    if head.startswith(b"RIFF"):
        return _RIFF.get(head[8:12], "application/octet-stream")
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return "video/quicktime" if brand == b"qt  " else "video/3gpp" if brand[:2] == b"3g" else "audio/x-m4a" if brand == b"M4A " else "video/mp4"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(stream) as z:
                names = z.namelist()
        except Exception:  # noqa: BLE001 - a broken archive is still just a zip
            names = []
        finally:
            stream.seek(0)
        return next((mime for prefix, mime in _OFFICE.items() if any(n.startswith(prefix) for n in names)), "application/zip")
    if b"\x00" in head:
        return "application/octet-stream"
    try:
        head.decode()
    except UnicodeDecodeError as err:
        if err.start < len(head) - 3:  # a character cut at the end of the sample is fine
            return "application/octet-stream"
    lower = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if lower.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<script", b"<iframe")):
        return "text/html"
    if b"<svg" in lower and lower.startswith(b"<"):
        return "image/svg+xml"
    return _TEXT.get(os.path.splitext(name)[1].lower(), "text/plain")


# --- uploads ---------------------------------------------------------------------------------


def normalize_name(original: str, content_type: str = "") -> str:
    """A safe stored name: ``snake_case`` base, a random part, and a cleaned extension (``.tar.gz`` is kept)."""
    original = original[-300:]
    m = re.search(r"(\.[^.]*)?\.[^.]*$", original)
    raw_ext = m[0] if m else ""
    ext = re.sub(r"[^\w.*\-+=#]+", "", raw_ext, flags=re.ASCII).strip(".")[-19:].strip(".")
    ext = "." + ext if ext else _EXTENSIONS.get(content_type, "")
    words = re.split(r"[\W_]+", original.removesuffix(raw_ext), flags=re.ASCII)
    base = "_".join(re.sub(r"(?<=[^A-Z])(?=[A-Z])", "_", w) for w in words if w).lower()[:100]
    if len(base) < 3:
        base += random_string(10, _ALPHABET)
    return f"{base}_{random_string(10, _ALPHABET)}{ext}"


class File:
    """A new file for a file field: ``record.set("doc", File.from_path("report.pdf"))``."""

    def __init__(self, stream: BinaryIO, original_name: str) -> None:
        self.stream, self.original_name = stream, original_name
        self.size = stream.seek(0, io.SEEK_END)
        self.content_type = detect_type(stream, original_name)
        self.name = normalize_name(original_name, self.content_type)

    @classmethod
    def from_bytes(cls, content: bytes, name: str) -> File:
        return cls(io.BytesIO(content), name)

    @classmethod
    def from_path(cls, path: str | Path) -> File:
        return cls.from_bytes(Path(path).read_bytes(), Path(path).name)

    def export(self) -> dict[str, Any]:
        """What API rules see as ``@request.body.field``."""
        return {"name": self.name, "originalName": self.original_name, "size": self.size}

    def __repr__(self) -> str:
        return f"File({self.name!r}, {self.size} bytes)"


def file_name(value: Any) -> str:
    """The stored name of a file field item: an existing name or a new ``File``."""
    return value.name if isinstance(value, File) else str(value)


# --- storage ---------------------------------------------------------------------------------


class DiskFull(OSError):
    """The disk has too little room left for more files."""


def close_to_others(path: str | Path) -> None:
    """Take away what other accounts of this machine may do with a file or folder. Its group keeps what it may do."""
    with contextlib.suppress(OSError):  # it doesn't exist, or another account owns it
        mode = os.stat(path).st_mode
        if mode & stat.S_IRWXO:
            os.chmod(path, stat.S_IMODE(mode) & ~stat.S_IRWXO)


class LocalStorage:
    """Files under one directory, addressed by ``a/b/c`` keys that can't leave it."""

    def __init__(self, root: str | Path, backups: Any = None) -> None:
        self.root = Path(root)
        self._backups = backups  # its `held` is a folder while a backup is made, else None

    def _remove(self, path: Path) -> None:
        """Delete a file. While a backup is made, move it away instead: the backup's records may still name it."""
        held = self._backups.held if self._backups else None
        if held is not None:
            target = held / path.relative_to(self.root)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(path, target)  # it copies if `storage` is on another disk
                return
            except OSError:  # there is no such file, or the backup has just ended
                pass
        path.unlink(missing_ok=True)

    def path(self, key: str) -> Path:
        parts = key.split("/")
        if any(p in ("", ".", "..") or "\\" in p or "\0" in p for p in parts):
            raise ValueError(f"invalid file key {key!r}")
        return self.root.joinpath(*parts)

    def exists(self, key: str) -> bool:
        return self.path(key).is_file()

    def write(self, key: str, stream: BinaryIO, content_type: str, original_name: str = "", *, overwrite: bool = False) -> None:
        path = self.path(key)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(path.parent).free - stream.seek(0, io.SEEK_END) < MIN_FREE:
            raise DiskFull("the disk is almost full")
        if not overwrite:  # reserve the name, which could be another record's file
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        md5 = hashlib.md5(usedforsecurity=False)
        stream.seek(0)
        try:
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp")
        except BaseException:
            if not overwrite:
                path.unlink(missing_ok=True)
            raise
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := stream.read(1 << 16):
                    md5.update(chunk)
                    out.write(chunk)
            attrs = {
                "user.cache_control": "", "user.content_disposition": "", "user.content_encoding": "", "user.content_language": "",
                "user.content_type": content_type,
                "user.metadata": {"original-filename": original_name[:255]} if original_name else {},
                "md5": base64.b64encode(md5.digest()).decode(),
            }  # fmt: skip
            path.with_name(path.name + ".attrs").write_text(json.dumps(attrs), encoding="utf-8")
            os.replace(tmp, path)  # last, so the reserved name only gets content once it's complete
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            if not overwrite:
                path.unlink(missing_ok=True)  # the empty reservation is ours
            raise

    def content_type(self, key: str) -> str:
        path = self.path(key)
        if by_ext := _BY_EXTENSION.get(path.suffix):
            return by_ext
        try:
            found = json.loads(path.with_name(path.name + ".attrs").read_text(encoding="utf-8")).get("user.content_type")
            if isinstance(found, str) and found:
                return found.partition(";")[0]
        except (OSError, ValueError, AttributeError):
            pass
        with path.open("rb") as f:
            return detect_type(f, path.name)

    def delete(self, key: str) -> None:
        """Delete a file and its thumbnails. Failures are logged: an orphaned file is harmless."""
        try:
            path = self.path(key)
        except ValueError:
            return  # a name this server would never store
        for p in (path, path.with_name(path.name + ".attrs")):
            try:
                self._remove(p)
            except OSError:
                log.warning("failed to delete %s", p, exc_info=True)
        shutil.rmtree(path.parent / f"thumbs_{path.name}", ignore_errors=True)
        try:
            path.parent.rmdir()  # only succeeds when empty
        except OSError:
            pass

    def delete_dir(self, key: str) -> None:
        path = self.path(key)
        if self._backups and self._backups.held is not None:
            for folder, _, files in path.walk():
                for name in files:
                    with contextlib.suppress(OSError):
                        self._remove(folder / name)
        shutil.rmtree(path, ignore_errors=True)

    def create_thumb(self, key: str, thumb_key: str, size: str) -> None:
        """Write a resized copy of an image. ``WxH`` crops from the center, ``t``/``b`` from the top or
        bottom, ``f`` fits inside, and a zero side keeps the aspect ratio."""
        m = THUMB_SIZE.fullmatch(size)
        w, h = (int(m[1]), int(m[2])) if m else (0, 0)
        if m is None or not (w or h):
            raise ValueError(f"invalid thumb size {size!r}")
        _thumb_thread.submit(self._create_thumb, key, thumb_key, w, h, m[3]).result()

    def _create_thumb(self, key: str, thumb_key: str, w: int, h: int, mode: str) -> None:
        from PIL import Image, ImageOps

        if self.exists(thumb_key):
            return  # another request made it while this one waited
        with Image.open(self.path(key), formats=("PNG", "JPEG", "GIF", "WEBP")) as source:
            kind, full = source.format, source.size
            if kind in ("JPEG", "MPO") and full[0] * full[1] <= MAX_JPEG_PIXELS:
                source.draft(None, (max(w, h), max(w, h)))  # both sides, because the picture may be stored on its side
            if source.width * source.height > (MAX_WEBP_PIXELS if kind == "WEBP" else MAX_THUMB_PIXELS):
                raise ValueError(f"the image is too large ({full[0]}x{full[1]})")
            ImageOps.exif_transpose(source, in_place=True)  # it would copy the whole image otherwise
            source.load()
            img: Image.Image = source
        if img.mode.startswith("I"):  # 16 bits of gray, which convert() would cut off at white
            img = img.convert("I").point(lambda v: v / 256).convert("L")
        if img.mode not in ("RGB", "RGBA", "L"):
            img = img.convert("RGBA")
        if w and h and mode == "f":
            img.thumbnail((w, h))
        else:
            target = (w or max(1, round(img.width * h / img.height)), h or max(1, round(img.height * w / img.width)))
            if target[0] * target[1] > MAX_THUMB_PIXELS:
                raise ValueError(f"the thumb size {w}x{h} is too large")
            img = ImageOps.fit(img, target, centering=(0.5, {"t": 0.0, "b": 1.0}.get(mode, 0.5))) if w and h else img.resize(target)
        kind = kind if kind in ("JPEG", "GIF") else "PNG"  # webp becomes png, like the reference server
        out = io.BytesIO()
        (img.convert("RGB") if kind == "JPEG" else img).save(out, kind)
        # without an empty file under this name first, which other visitors would get
        self.write(thumb_key, out, f"image/{kind.lower()}", overwrite=True)
