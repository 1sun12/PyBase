"""File fields: uploads, downloads, protected files, thumbnails, cleanup and the body limit."""

import io
import json
import os
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from pybase.core import records
from pybase.core.tokens import new_auth_token, new_token
from pybase.tools.filesystem import File, LocalStorage, detect_type, normalize_name

URL = "/api/collections/docs/records"


def png(size=(40, 20), kind="PNG"):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, kind)
    return out.getvalue()


@pytest.fixture
def docs(client, su):
    rules = dict.fromkeys(("listRule", "viewRule", "createRule", "updateRule", "deleteRule"), "")
    r = client.post("/api/collections", headers=su, json={"name": "docs", **rules, "fields": [
        {"type": "text", "name": "title"},
        {"type": "file", "name": "one", "maxSize": 100_000, "thumbs": ["10x10", "10x0", "0x10", "10x10f", "10x10t", "10x10b"]},
        {"type": "file", "name": "many", "maxSelect": 3},
        {"type": "file", "name": "image", "mimeTypes": ["image/png", "text/csv"]},
        {"type": "file", "name": "secret", "protected": True},
    ]})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


def up(client, *parts, url=URL, method="POST", **kw):
    return client.request(method, url, files=[(k, v if isinstance(v, tuple) else (None, v)) for k, v in parts], **kw)


def stored(app, rec=None):
    """Every stored file, without the .attrs files."""
    root = app.storage.root
    files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and p.suffix != ".attrs"} if root.exists() else set()
    return {f for f in files if rec is None or rec["id"] in f}


def get(client, rec, name, **params):
    return client.get(f"/api/files/docs/{rec['id']}/{name}", params=params)


@pytest.mark.parametrize("name, expected", [
    ("My Report.txt", r"my_report_[a-z0-9]{10}\.txt"), ("a.tar.gz", r"a[a-z0-9]{10}_[a-z0-9]{10}\.tar\.gz"),
    ("../../etc/passwd", r"[a-z_0-9]+\.etcpasswd"), ("x\x00y/..\\z.p/h\\p", r"[a-z_0-9]+\.[\w.]+"),
    (".htaccess", r"[a-z0-9]{10}_[a-z0-9]{10}\.htaccess"), ("日本.png", r"[a-z0-9]{10}_[a-z0-9]{10}\.png"), ("camelCase", r"camel_case_[a-z0-9]{10}"),
    ("a" * 500 + ".txt", r"a{100}_[a-z0-9]{10}\.txt"),
])  # fmt: skip
def test_names_are_safe(name, expected):
    import re

    out = normalize_name(name)
    assert re.fullmatch(expected, out), out
    assert len(out) <= 150 and not out.startswith(".") and "/" not in out and "\\" not in out and "\0" not in out


def test_storage_keys_cannot_leave_the_root(tmp_path):
    s = LocalStorage(tmp_path / "storage")
    for key in ("../x", "a/../../x", "/etc/passwd", "a//b", "", "a/..", "a\\b", "a\0b"):
        with pytest.raises(ValueError):
            s.path(key)


def test_types_come_from_the_content():
    def kind(data, name="x"):
        return detect_type(io.BytesIO(data), name)

    docx = io.BytesIO()
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml", "<x/>")
    assert kind(png(), "evil.html") == "image/png"
    assert kind(png(kind="WEBP")) == "image/webp"
    assert kind(b"<!DOCTYPE html><script>", "pic.png") == "text/html"
    assert kind(b'<?xml version="1.0"?><svg onload="x">', "pic.png") == "image/svg+xml"
    assert kind(b"a,b\n1,2", "data.csv") == "text/csv"
    assert kind("é".encode() * 4000) == "text/plain"
    assert kind(b"\x00\x01\x02") == "application/octet-stream"
    assert kind(docx.getvalue()).endswith("wordprocessingml.document")


def test_upload_download_replace_delete(client, app, docs):
    r = up(client, ("title", "t"), ("one", ("A b.txt", b"hello")), ("many", ("1.txt", b"1")), ("many", ("2.txt", b"2")))
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["one"].startswith("a_b") and len(rec["many"]) == 2 and rec["secret"] == ""
    f = get(client, rec, rec["one"])
    assert (f.status_code, f.content, f.headers["content-type"].split(";")[0]) == (200, b"hello", "text/plain")
    assert f.headers["content-disposition"] == f'attachment; filename="{rec["one"]}"'
    assert "sandbox" in f.headers["content-security-policy"] and "x-frame-options" not in f.headers
    assert f.headers["x-content-type-options"] == "nosniff"
    part = client.get(f"/api/files/docs/{rec['id']}/{rec['one']}", headers={"Range": "bytes=1-2"})
    assert (part.status_code, part.content) == (206, b"el")

    url = f"{URL}/{rec['id']}"
    new = up(client, ("one", ("new.txt", b"new")), ("many+", ("3.txt", b"3")), ("many-", rec["many"][0]), url=url, method="PATCH").json()
    assert new["many"][0] == rec["many"][1] and len(new["many"]) == 2
    assert get(client, rec, rec["one"]).status_code == 404
    assert len(stored(app)) == 3
    # names sent next to an upload are kept, the others are removed
    kept = up(client, ("many", new["many"][0]), ("many", ("4.txt", b"4")), url=url, method="PATCH").json()
    assert kept["many"][0] == new["many"][0] and len(kept["many"]) == 2 and new["many"][1] not in kept["many"]
    assert client.patch(url, json={"one": None, "many": []}).json()["one"] == ""
    assert stored(app) == set()


def test_deleting_records_and_collections_deletes_files(client, app, docs, su):
    a, b = (up(client, ("one", ("x.txt", b"x"))).json() for _ in range(2))
    assert client.delete(f"{URL}/{a['id']}").status_code == 204
    assert stored(app, a) == set() and len(stored(app, b)) == 1
    assert client.delete("/api/collections/docs", headers=su).status_code == 204
    assert stored(app) == set()


def test_validation(client, app, docs):
    def code(r, field):
        assert r.status_code == 400, r.text
        return r.json()["data"][field]["code"]

    assert code(up(client, ("one", ("x.bin", b"x" * 100_001))), "one") == "validation_file_size_limit"
    assert code(up(client, ("image", ("x.png", b"<html>not an image"))), "image") == "validation_invalid_mime_type"
    assert code(up(client, *[("many", (f"{i}.txt", b"x")) for i in range(4)]), "many") == "validation_too_many_files"
    assert up(client, ("image", ("x.csv", b"a,b"))).status_code == 200
    # plain names can't be claimed: not another record's file, not a path
    other = up(client, ("secret", ("s.txt", b"s"))).json()
    for name in (other["secret"], f"../{other['id']}/{other['secret']}", "x.txt"):
        assert code(client.post(URL, json={"one": name}), "one") == "validation_invalid_file"
        assert code(client.patch(f"{URL}/{other['id']}", json={"one": name}), "one") == "validation_invalid_file"
    assert len(stored(app)) == 2  # refused uploads leave nothing behind


def test_failed_saves_leave_no_files(client, app, docs):
    rec = up(client, ("one", ("old.txt", b"old"))).json()
    before = stored(app)

    @app.on_record_update_execute("docs")
    def fail(e):
        e.next()
        raise ValueError("after the write")

    assert up(client, ("one", ("new.txt", b"new")), url=f"{URL}/{rec['id']}", method="PATCH").status_code == 400
    assert stored(app) == before
    with pytest.raises(RuntimeError):
        with app.db.write():  # an outer transaction that rolls back later
            app.records("docs").create({"one": File.from_bytes(b"x", "x.txt")})
            app.records("docs").delete(rec["id"])
            raise RuntimeError
    assert stored(app) == before and get(client, rec, rec["one"]).content == b"old"


def test_dangerous_types_are_downloads(client, docs):
    for name, data in (("a.html", b"<html><script>alert(1)</script>"), ("a.svg", b"<svg onload='alert(1)'/>"), ("a.png", b"<script>alert(1)</script>")):
        rec = up(client, ("one", (name, data, "image/png"))).json()
        assert get(client, rec, rec["one"]).headers["content-disposition"].startswith("attachment")
    for name in ("a.js", "a.mjs"):  # a script tag runs a download too, unless its type is no script
        rec = up(client, ("one", (name, b"alert(1)", "text/javascript"))).json()
        r = get(client, rec, rec["one"])
        assert r.content == b"alert(1)" and r.headers["content-type"].startswith("text/plain") and r.headers["x-content-type-options"] == "nosniff"
    rec = up(client, ("one", ("a.png", png()))).json()
    assert get(client, rec, rec["one"]).headers["content-disposition"].startswith("inline")
    assert get(client, rec, rec["one"], download="1").headers["content-disposition"].startswith("attachment")


def test_protected_files(client, app, docs, su, user_auth):
    client.patch("/api/collections/docs", headers=su, json={"viewRule": "@request.auth.id = title && @request.context = 'protectedFile'"})
    user = app.records("users").get("user00000000001")
    rec = up(client, ("title", user.id), ("secret", ("s.txt", b"s"))).json()
    path = f"/api/files/docs/{rec['id']}/{rec['secret']}"
    assert client.get(path).status_code == 404
    assert client.get(path, headers=user_auth).status_code == 404  # only a file token counts
    assert client.get(path, params={"token": new_auth_token(user)}).status_code == 404
    token = client.post("/api/files/token", headers=user_auth).json()["token"]
    assert client.get(path, params={"token": token}).content == b"s"
    assert client.get("/api/collections", headers={"Authorization": token}).status_code == 401  # and a file token can't log in
    stranger = app.records("users").create({"email": "stranger@example.com", "password": rec["id"]})
    assert client.get(path, params={"token": new_token(stranger, "file")}).status_code == 404
    client.patch("/api/collections/docs", headers=su, json={"viewRule": None})
    assert client.get(path, params={"token": token}).status_code == 404
    assert client.get(path, params={"token": client.post("/api/files/token", headers=su).json()["token"]}).status_code == 200
    assert client.post("/api/files/token").status_code == 401


@pytest.mark.parametrize("size, expected", [
    ("100x100", (100, 100)), ("10x10", (10, 10)), ("10x10t", (10, 10)), ("10x10b", (10, 10)), ("10x10f", (10, 5)), ("10x0", (10, 5)),
    ("0x10", (20, 10)), ("11x11", (40, 20)),
])  # fmt: skip
def test_thumbs(client, app, docs, size, expected):
    for kind, out in (("PNG", "PNG"), ("JPEG", "JPEG"), ("GIF", "GIF"), ("WEBP", "PNG" if expected != (40, 20) else "WEBP")):
        rec = up(client, ("one", (f"a.{kind.lower()}", png(kind=kind)))).json()
        r = get(client, rec, rec["one"], thumb=size)
        img = Image.open(io.BytesIO(r.content))
        assert (r.status_code, img.size, img.format) == (200, expected, out)
        assert r.headers["content-type"] == f"image/{out.lower()}"
        client.delete(f"{URL}/{rec['id']}")
    assert stored(app) == set()


def test_broken_images_fall_back_to_the_original(client, docs):
    broken = png()[:40]
    rec = up(client, ("one", ("a.png", broken))).json()
    assert get(client, rec, rec["one"], thumb="10x10").content == broken


def test_rules_see_uploads(client, su, docs):
    client.patch("/api/collections/docs", headers=su, json={"createRule": "@request.body.one.size < 5 && @request.body.many:length < 2"})
    assert up(client, ("one", ("a.txt", b"1234"))).status_code == 200
    assert up(client, ("one", ("a.txt", b"12345"))).status_code == 400
    assert up(client, ("one", ("a.txt", b"1")), ("many", ("a", b"1")), ("many", ("b", b"1"))).status_code == 400


def test_empty_file_input_clears_the_field(client, docs):
    rec = up(client, ("one", ("a.txt", b"1"))).json()
    boundary = "xx"
    body = f'--{boundary}\r\nContent-Disposition: form-data; name="one"; filename=""\r\n\r\n\r\n--{boundary}--\r\n'
    r = client.patch(f"{URL}/{rec['id']}", content=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    assert (r.status_code, r.json()["one"]) == (200, "")


def test_body_limit_follows_the_file_fields(client, su, docs):
    big = b"x" * (33 << 20)
    assert up(client, ("one", ("a.bin", big))).status_code == 400  # read, then refused by the field's own limit
    client.post("/api/collections", headers=su, json={"name": "plain", "createRule": ""})
    r = up(client, ("one", ("a.bin", big)), url="/api/collections/plain/records")
    assert (r.status_code, r.json()["status"]) == (413, 413)

    def chunks():  # no Content-Length to check up front
        yield b'--xx\r\nContent-Disposition: form-data; name="a"; filename="a"\r\n\r\n'
        for _ in range(33):
            yield b"x" * (1 << 20)
        yield b"\r\n--xx--\r\n"

    r = client.post("/api/collections/plain/records", content=chunks(), headers={"Content-Type": "multipart/form-data; boundary=xx"})
    assert r.status_code == 413


def test_attrs_file_is_compatible(app, client, docs):
    rec = up(client, ("one", ("A.txt", b"hello"))).json()
    attrs = json.loads((app.storage.root / docs["id"] / rec["id"] / (rec["one"] + ".attrs")).read_text())
    assert attrs["user.content_type"] == "text/plain" and attrs["user.metadata"] == {"original-filename": "A.txt"}
    assert attrs["md5"] == "XUFAKrxLKna5cZ2REBfFkg=="


def test_file_hooks(client, app, docs):
    rec = up(client, ("one", ("a.txt", b"1"))).json()

    @app.on_file_download_request("docs")
    def rename(e):
        e.served_name = "nice.txt"
        e.next()

    assert 'filename="nice.txt"' in get(client, rec, rec["one"]).headers["content-disposition"]


def test_storage_never_overwrites_a_file(tmp_path):
    s = LocalStorage(tmp_path)
    s.write("c/r/a.txt", io.BytesIO(b"first"), "text/plain")
    with pytest.raises(FileExistsError):
        s.write("c/r/a.txt", io.BytesIO(b"second"), "text/plain")
    assert (tmp_path / "c/r/a.txt").read_bytes() == b"first"
    assert sorted(p.name for p in (tmp_path / "c/r").iterdir()) == ["a.txt", "a.txt.attrs"]  # no temp file left


@pytest.mark.parametrize("validate", [True, False])
def test_new_record_with_a_taken_id_writes_no_files(app, docs, monkeypatch, validate):
    # files go to a folder named after the record id: a taken id must never reach another record's folder
    owner = app.records("docs").create({"one": File.from_bytes(b"mine", "a.txt")})
    writes = []
    real = LocalStorage.write
    monkeypatch.setattr(LocalStorage, "write", lambda self, key, *a, **kw: (writes.append(key), real(self, key, *a, **kw)))
    rec = app.records("docs").new({"id": owner.id, "one": File.from_bytes(b"theirs", "a.txt")})
    with pytest.raises(Exception):  # noqa: B017 - a validation error or the database's unique constraint
        records.save(app, rec, validate_fields=validate)
    assert writes == []
    [path] = stored(app, {"id": owner.id})
    assert (app.storage.root / path).read_bytes() == b"mine"


def test_two_visitors_can_make_the_same_thumb(tmp_path, monkeypatch):
    s = LocalStorage(tmp_path)
    s.write("c/r/a.png", io.BytesIO(png()), "image/png")
    ready = []
    replace = os.replace

    def as_the_first_one_ends(source, target):
        ready.append(s.exists("c/r/thumb.png"))
        if len(ready) == 1:
            s._create_thumb("c/r/a.png", "c/r/thumb.png", 10, 10, "")
        replace(source, target)

    monkeypatch.setattr(os, "replace", as_the_first_one_ends)
    s.create_thumb("c/r/a.png", "c/r/thumb.png", "10x10")
    assert ready == [False, False]  # an unfinished one can't be found, or a visitor would get an empty image
    assert Image.open(tmp_path / "c/r/thumb.png").size == (10, 10)


def test_thumbs_of_16_bit_images_keep_their_brightness(tmp_path):
    s = LocalStorage(tmp_path)
    out = io.BytesIO()
    Image.new("I;16", (40, 20), 20000).save(out, "PNG")
    s.write("c/r/a.png", out, "image/png")
    s.create_thumb("c/r/a.png", "c/r/thumb.png", "10x10")
    assert Image.open(tmp_path / "c/r/thumb.png").convert("L").getpixel((5, 5)) == 20000 // 256


def at_the_same_time(app, client, *requests):
    """Send the requests so that each has read the record before the first one saves."""
    all_loaded = threading.Barrier(len(requests))
    app.on_record_update_request("docs")(lambda e: (all_loaded.wait(5), e.next())[1])
    with ThreadPoolExecutor(len(requests)) as pool:
        return list(pool.map(lambda send: send(), requests))


def test_uploads_at_the_same_time_are_all_kept(app, client, docs):
    rec = up(client, ("many", ("old.txt", b"old"))).json()
    url = f"{URL}/{rec['id']}"
    answers = at_the_same_time(app, client,
        lambda: up(client, ("many+", ("a.txt", b"a")), url=url, method="PATCH"),
        lambda: up(client, ("+many", ("b.txt", b"b")), url=url, method="PATCH"),
        lambda: client.patch(url, json={"many-": rec["many"]}))  # fmt: skip
    assert [r.status_code for r in answers] == [200] * 3
    names = client.get(url).json()["many"]
    assert sorted(n[0] for n in names) == ["a", "b"]
    assert {f.rpartition("/")[2] for f in stored(app)} == set(names)


def test_uploads_at_the_same_time_respect_the_limit(app, client, docs):
    rec = up(client, *[("many", (f"{i}.txt", b"x")) for i in range(2)]).json()
    url = f"{URL}/{rec['id']}"
    answers = at_the_same_time(app, client, *[lambda: up(client, ("many+", ("new.txt", b"new")), url=url, method="PATCH")] * 2)
    assert sorted(r.status_code for r in answers) == [200, 400]
    names = client.get(url).json()["many"]
    assert len(names) == 3 and {f.rpartition("/")[2] for f in stored(app)} == set(names)


@pytest.mark.parametrize("validate", [True, False])
def test_a_rolled_back_save_keeps_its_uploads(app, docs, validate):
    rec = app.records("docs").new({"one": File.from_bytes(b"one", "one.txt"), "many": [File.from_bytes(b"a", "a.txt")]})
    with pytest.raises(RuntimeError), app.db.write():
        app.save(rec)
        rec.set("many+", File.from_bytes(b"b", "b.txt"))
        app.save(rec)
        raise RuntimeError("the outer transaction fails")
    assert stored(app) == set()
    records.save(app, rec, validate_fields=validate)
    saved = app.records("docs").get(rec.id)
    names = [saved.get("one"), *saved.get("many")]
    assert [n[0] for n in names] == ["o", "a", "b"]
    assert [(app.storage.root / saved.files_path / n).read_bytes() for n in names] == [b"one", b"a", b"b"]
