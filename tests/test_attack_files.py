"""Attack suite: uploads and downloads. Every hostile file is built here."""

# ruff: noqa: F811 - the fixtures are imported from test_files

import http.client
import io
import json
import secrets
import socket
import struct
import threading
import time
import zlib

import pytest
from PIL import Image, ImageOps

from pybase.core.tokens import new_auth_token, new_token
from pybase.tools import filesystem

from test_files import URL, get, png, stored, up
from test_files import docs  # noqa: F401 - fixture


def everything(tmp_path):
    return {p for p in tmp_path.rglob("*") if p.is_file() and p.name not in ("data.db-wal", "data.db-shm", "auxiliary.db-wal", "auxiliary.db-shm")}


@pytest.mark.parametrize("name", [
    "../../x.txt", "..\\..\\x.txt", "/etc/passwd", "C:\\x.txt", "..%2f..%2fx.txt", "..%252fx.txt", "a\x00.txt", "..", ".", "....//x",
    "x" * 1000 + "." + "y" * 1000,
])  # fmt: skip
def test_an_upload_stays_in_its_record_folder(client, app, docs, tmp_path, name):
    before = everything(tmp_path)
    r = up(client, ("one", (name, b"data")))
    new = everything(tmp_path) - before
    if r.status_code != 200:
        assert not new
        return
    folder = app.storage.root / docs["id"] / r.json()["id"]
    assert len(new) == 2 and all(p.parent == folder for p in new), new


TRICKS = ["..", "%2e%2e", "%2e%2e%2f%2e%2e%2fdata.db", "..%2f..%2f..%2fdata.db", "..%252f..%252fdata.db", "..%5c..%5cdata.db",
          "%00", "x%00.txt", "%2fetc%2fpasswd", "../../../data.db", "/etc/passwd"]  # fmt: skip


def raw_get(port, path):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("GET", path)
    r = connection.getresponse()
    return r.status, r.read()


def test_a_download_address_cannot_leave_the_record(client, docs, server):
    rec = up(client, ("one", ("a.txt", b"mine"))).json()
    parts = ["docs", rec["id"], rec["one"]]
    assert raw_get(server[1], "/api/files/" + "/".join(parts)) == (200, b"mine")
    for trick in TRICKS:
        for i in range(3):
            path = "/api/files/" + "/".join(parts[:i] + [trick] + parts[i + 1 :])
            status, body = raw_get(server[1], path)
            assert status in (400, 404) and b"SQLite" not in body and b"root:" not in body, (path, status)
        status, body = raw_get(server[1], "/api/files/" + "/".join(parts) + f"?thumb={trick}")
        assert (status, body) == (200, b"mine"), trick
    assert raw_get(server[1], "/api/health")[0] == 200


def test_a_name_from_another_record_field_or_collection_is_not_served(client, app, su, docs):
    mine, theirs = up(client, ("one", ("a.txt", b"a"))).json(), up(client, ("one", ("b.txt", b"b")), ("many", ("c.txt", b"c"))).json()
    for name in (theirs["one"], theirs["many"][0], mine["one"] + ".attrs", f"thumbs_{mine['one']}"):
        assert get(client, mine, name).status_code == 404
    assert client.get(f"/api/files/users/{mine['id']}/{mine['one']}").status_code == 404


@pytest.mark.parametrize("key", ["one", "one+", "+one", "many", "many+", "+many", "many-"])
def test_a_record_cannot_claim_or_remove_files_it_does_not_own(client, app, docs, key):
    victim = up(client, ("one", ("v.txt", b"v")), ("many", ("w.txt", b"w"))).json()
    mine = up(client, ("title", "mine")).json()
    before = stored(app)
    for name in (victim["one"], victim["many"][0], f"../{victim['id']}/{victim['one']}"):
        client.patch(f"{URL}/{mine['id']}", json={key: name})
        now = client.get(f"{URL}/{mine['id']}").json()
        assert not now["one"] and not now["many"], (key, name)
    assert stored(app) == before and get(client, victim, victim["one"]).content == b"v"


def test_protected_files_need_a_current_file_token(client, app, su, docs, user_auth):
    client.patch("/api/collections/docs", headers=su, json={"viewRule": "@request.auth.id != ''"})
    rec = up(client, ("secret", ("s.png", png())), headers=user_auth).json()
    path = f"/api/files/docs/{rec['id']}/{rec['secret']}"
    user = app.records("users").get("user00000000001")
    good = new_token(user, "file")
    for thumb in ("", "100x100"):  # a copy in a cache would be there for others, and after the token has expired
        r = client.get(path, params={"token": good, "thumb": thumb})
        assert (r.status_code, r.headers["cache-control"]) == (200, "private, no-store")
    bad = {"none": "", "login": new_auth_token(user), "expired": new_token(user, "file", -10), "forged": good[:-4] + "AAAA"}
    for why, token in bad.items():
        for thumb in ("", "100x100"):
            assert client.get(path, params={"token": token, "thumb": thumb}).status_code == 404, (why, thumb)
    user.set("password", secrets.token_hex(8))
    app.save(user)
    assert client.get(path, params={"token": good}).status_code == 404


@pytest.mark.parametrize("rule", [None, "@request.auth.id != ''"])
def test_a_view_protects_a_file_with_its_own_view_rule(client, su, docs, rule):
    rec = up(client, ("secret", ("s.txt", b"s")), headers=su).json()
    query = {"name": "shown", "type": "view", "viewQuery": "select id, secret from docs", "viewRule": rule}
    r = client.post("/api/collections", headers=su, json=query)
    assert r.status_code == 200, r.text
    assert next(f for f in r.json()["fields"] if f["name"] == "secret")["protected"]
    assert client.get(f"/api/files/shown/{rec['id']}/{rec['secret']}").status_code == 404


@pytest.mark.parametrize(("name", "data", "claimed"), [
    ("a.html", b"<!DOCTYPE html><script>alert(1)</script>", "image/png"),
    ("a.png", b"  <HTML><script>alert(1)</script>", "image/png"),
    ("a.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>", "text/plain"),
    ("a.txt", b"<?xml version='1.0'?><svg onload='alert(1)'/>", "text/plain"),
    ("a.xml", b"<?xml version='1.0'?><x:script xmlns:x='http://www.w3.org/1999/xhtml'>alert(1)</x:script>", "text/xml"),
    ("a.pdf", b"%PDF-1.7\n<script>alert(1)</script>", "application/pdf"),
    ("a.html", b"GIF89a<script>alert(1)</script>", "image/gif"),
    ('a"\r\nSet-Cookie: x=1;.html', b"<html>", "text/html"),
    ("a.html\r\n\r\n<script>", b"<html>", "text/html"),
])  # fmt: skip
def test_an_uploaded_page_cannot_run_scripts(client, docs, name, data, claimed):
    r = up(client, ("one", (name, data, claimed)))
    if r.status_code != 200:
        return
    served = get(client, r.json(), r.json()["one"])
    assert served.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in served.headers["content-security-policy"] and "default-src 'none'" in served.headers["content-security-policy"]
    assert "set-cookie" not in served.headers
    kind = served.headers["content-type"].partition(";")[0]
    assert served.headers["content-disposition"].startswith("attachment") or kind in ("image/gif", "application/pdf"), kind


def huge_png():
    """A few bytes that say they are 100000 x 100000 pixels."""
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
    header = struct.pack(">IIBBBBB", 100_000, 100_000, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\0" * 100)) + chunk(b"IEND", b"")


def many_frames():
    out = io.BytesIO()
    frames = [Image.new("P", (200, 200), i % 256) for i in range(500)]
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:])
    return out.getvalue()


@pytest.mark.parametrize("data", [huge_png, many_frames, lambda: png()[:40], lambda: b"\x89PNG\r\n\x1a\n" + b"x" * 100, lambda: b"%PDF-1.7"],
                         ids=["huge", "frames", "cut-off", "garbage", "not-an-image"])  # fmt: skip
def test_a_hostile_image_does_not_break_thumbs(client, docs, data):
    content = data()
    rec = up(client, ("one", ("a.png", content))).json()
    if "one" not in rec:
        return  # refused at upload is fine too
    r = get(client, rec, rec["one"], thumb="10x10")
    assert r.status_code == 200 and len(r.content) <= max(len(content), 10_000)
    assert client.get("/api/health").status_code == 200


def test_waiting_thumbs_do_not_stop_other_requests(client, app, docs):
    app.save_settings({"trustedProxy": {"headers": ["X-Forwarded-For"]}})
    rec = up(client, ("one", ("a.png", png()))).json()
    busy = threading.Event()
    filesystem._thumb_thread.submit(busy.wait, 30)  # thumbs are made one after the other
    asking = [threading.Thread(target=get, args=(client, rec, rec["one"]), kwargs={"thumb": "10x10"}) for _ in range(60)]  # more than the 40 threads
    health = []
    other = {"X-Forwarded-For": "198.51.100.1"}
    check = threading.Thread(target=lambda: health.append(client.get("/api/health", headers=other).status_code))
    try:
        for t in asking:
            t.start()
        time.sleep(1)  # until they are all waiting
        check.start()
        check.join(10)
        assert health == [200]
    finally:
        busy.set()
        for t in asking:
            t.join(10)
        check.join(10)


def test_an_image_over_the_pixel_limit_is_served_as_it_is(client, docs, monkeypatch):
    monkeypatch.setattr(filesystem, "MAX_THUMB_PIXELS", 500)  # png() is 40 x 20
    data = png()
    rec = up(client, ("one", ("a.png", data))).json()
    r = get(client, rec, rec["one"], thumb="10x10")
    assert (r.status_code, r.content) == (200, data)


def thumb(app, image, kind, **options):
    """A 100x100 thumb of ``image``, stored without the size limits of an upload."""
    out = io.BytesIO()
    image.save(out, kind, **options)
    app.storage.write("a/b/image", out, f"image/{kind.lower()}")
    app.storage.create_thumb("a/b/image", "a/b/thumb", "100x100")
    return Image.open(app.storage.path("a/b/thumb"))


@pytest.mark.parametrize("kind, size", [("PNG", (5200, 5000)), ("JPEG", (8000, 6500)), ("WEBP", (4200, 3000))])
def test_an_image_that_needs_too_much_memory_gets_no_thumb(app, kind, size):
    with pytest.raises(ValueError, match=f"too large \\({size[0]}x{size[1]}\\)"):
        thumb(app, Image.new("L", size), kind)


def test_a_webp_photo_of_a_phone_gets_a_thumb(app):
    assert thumb(app, Image.new("L", (4032, 3024)), "WEBP").size == (100, 100)


def test_a_large_photo_is_not_decoded_at_its_full_size(app, monkeypatch):
    decoded = []
    real = ImageOps.exif_transpose
    monkeypatch.setattr(ImageOps, "exif_transpose", lambda img, **kw: (decoded.append(img.size), real(img, **kw))[1])
    photo = Image.new("RGB", (8000, 6000), "red")
    photo.paste("blue", (0, 3000, 8000, 6000))
    exif = Image.Exif()
    exif[274] = 6  # stored on its side: the bottom of the file is the left of the picture
    small = thumb(app, photo, "JPEG", exif=exif)
    assert decoded == [(1000, 750)] and small.size == (100, 100)
    left, right = small.getpixel((5, 50)), small.getpixel((95, 50))
    assert left[2] > 200 > 50 > left[0] and right[0] > 200 > 50 > right[2]


@pytest.mark.parametrize("parts", [
    [("many", (f"{i}.txt", b"x")) for i in range(4)],
    [("one", ("a.txt", b"x" * 100_001))],
    [("image", ("a.png", b"<html>", "image/png"))],
    [("image", ("a.csv", b"\x00\x01", "text/csv"))],
    [("many", ("ok.txt", b"x")), ("one", ("a.txt", b"x" * 100_001))],
    [("one", ("a.txt", b"x")), ("nope", "x"), ("image", ("a.png", b"x", "image/png"))],
], ids=["too-many", "too-big", "false-png", "false-csv", "one-good-one-bad", "bad-type-after-good"])  # fmt: skip
def test_a_refused_upload_leaves_nothing(client, app, docs, parts):
    r = up(client, *parts)
    assert r.status_code == 400, r.text
    assert stored(app) == set() and client.get(URL).json()["items"] == []


def test_two_files_for_one_place_keep_only_one(client, app, docs):
    r = up(client, ("one", ("a.txt", b"a")), ("one", ("b.txt", b"b")))
    assert r.status_code == 200 and len(stored(app)) == 1


BODY = b'--b\r\nContent-Disposition: form-data; name="one"; filename="a.txt"\r\n\r\n' + b"x" * 10_000 + b"\r\n--b--\r\n"


def upload_head(length):
    return f"POST {URL} HTTP/1.1\r\nHost: x\r\nContent-Type: multipart/form-data; boundary=b\r\nContent-Length: {length}\r\n\r\n".encode()


@pytest.mark.parametrize("length", [len(BODY) + 5000, 10**12], ids=["long", "huge"])
def test_an_upload_that_never_arrives_stores_nothing(client, app, docs, server, length):
    with socket.create_connection(("127.0.0.1", server[1]), 10) as s:
        s.sendall(upload_head(length) + BODY)
    assert raw_get(server[1], "/api/health")[0] == 200
    time.sleep(0.5)  # the server has no answer to wait for
    assert stored(app) == set() and json.loads(raw_get(server[1], URL)[1])["items"] == []


def test_a_cut_off_upload_is_refused(client, app, docs, server):
    cut = BODY[:-5000]
    with socket.create_connection(("127.0.0.1", server[1]), 10) as s:
        s.sendall(upload_head(len(cut)) + cut)
        assert s.recv(65536).startswith(b"HTTP/1.1 400")
