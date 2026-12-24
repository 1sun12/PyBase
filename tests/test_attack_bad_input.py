"""Attack suite: requests no normal client sends. The answer is never a 500 or a closed connection."""

import json
import socket

import pytest

LIST = "/api/collections/public/records"
DEEP = "[" * 100_000 + "]" * 100_000


def exchange(port, request):
    """Send raw bytes and return the whole answer."""
    with socket.create_connection(("127.0.0.1", port), 10) as s:
        s.sendall(request)
        answer = b""
        try:
            while chunk := s.recv(65536):
                answer += chunk
        except ConnectionResetError:
            pass
    return answer


def request(method, path=LIST, headers=(), body=b""):
    head = [f"{method} {path} HTTP/1.1".encode("latin-1"), b"Host: x", b"Connection: close", *headers]
    if body:
        head.append(b"Content-Length: %d" % len(body))
    return b"\r\n".join(head) + b"\r\n\r\n" + body


def status(answer):
    assert answer.startswith(b"HTTP/1.1 "), answer[:100]
    return int(answer[9:12])


def part(name, value, extra=""):
    return f'--b\r\nContent-Disposition: form-data; name="{name}"{extra}\r\n\r\n{value}\r\n'.encode()


def json_type(body, content_type=b"application/json"):
    return {"headers": [b"Content-Type: " + content_type], "body": body}


def form(body, content_type=b"multipart/form-data; boundary=b"):
    return {"headers": [b"Content-Type: " + content_type], "body": body}


HEADERS = [b"Authorization", b"Content-Type", b"User-Agent", b"Origin", b"X-Forwarded-For", b"Content-Length", b"Access-Control-Request-Headers"]
BAD = {
    "json-deep": json_type(DEEP.encode()),
    "json-huge-number": json_type(b'{"title": 1e999999}'),
    "json-long-number": json_type(b'{"title": ' + b"9" * 100_000 + b"}"),
    "json-nan": json_type(b'{"title": NaN}'),
    "json-half-pair": json_type(b'{"title": "\\ud800"}'),
    "json-list": json_type(b"[1, 2]"),
    "json-text": json_type(b'"text"'),
    "json-not-utf8": json_type(b'{"title": "\xff\xfe"}'),
    "json-wrong-type-header": json_type(b"{}", b"text/plain"),
    "form-no-boundary": form(part("title", "x") + b"--b--\r\n", b"multipart/form-data"),
    "form-strange-boundary": form(b"--b--\r\n", b"multipart/form-data; boundary=" + b"b" * 10_000),
    "form-thousands-of-parts": form(b"".join(part(f"f{i}", "x") for i in range(5000)) + b"--b--\r\n"),
    "form-no-name": form(b"--b\r\nContent-Disposition: form-data\r\n\r\nx\r\n--b--\r\n"),
    "form-bad-payload": form(part("@jsonPayload", "{") + b"--b--\r\n"),
    "form-deep-payload": form(part("@jsonPayload", DEEP) + b"--b--\r\n"),
    "form-list-payload": form(part("@jsonPayload", "[1]") + b"--b--\r\n"),
    "form-garbage": form(b"\x00" * 1000),
    "urlencoded-garbage": form(b"%zz=%ff&" * 1000, b"application/x-www-form-urlencoded"),
}
for name in HEADERS:
    for label, value in (("long", b"a" * 20_000), ("empty", b""), ("bytes", b"\xff\xfe\x80")):
        BAD[f"{name.decode()}-{label}"] = {"headers": [name + b": " + value], "body": b""}
    value = b"0" if name == b"Content-Length" else b"1"  # "1" would announce a byte that never comes
    BAD[f"{name.decode()}-repeated"] = {"headers": [name + b": " + value] * 50, "body": b""}
ADDRESSES = ["%", "%zz", "%ff", "?page=-1&perPage=-1", "?page=" + "9" * 100, "?perPage=" + "9" * 100, "?page=x&perPage=y",
             "?" + "&".join(f"a{i}=1" for i in range(5000)), "?filter=%00", "?sort=%ff", "?fields=" + "a," * 5000, "?expand=" + "next." * 1000]  # fmt: skip


# all cases in one test each, because starting a server takes longer than all of them together
@pytest.mark.parametrize("method", ["POST", "GET"])
def test_a_malformed_request_gets_a_proper_answer(server, method):
    for case, parts in BAD.items():
        answer = exchange(server[1], request(method, **parts))
        code = status(answer)
        assert code < 500, (case, answer[-300:])
        if code >= 400 and b"application/json" in answer:
            assert json.loads(answer.partition(b"\r\n\r\n")[2])["status"] == code, case
        assert status(exchange(server[1], request("GET"))) == 200, case


def test_a_malformed_address_gets_a_proper_answer(server):
    for address in ADDRESSES:
        path = LIST + address if address.startswith("?") else f"{LIST}/{address}"
        assert status(exchange(server[1], request("GET", path))) < 500, address[:50]
        assert status(exchange(server[1], request("GET"))) == 200, address[:50]


VALUES = [None, True, 0, -1, 1.5, 10**400, 2**63, "", " ", "x" * 1_000_000, "\x00", "‮", [], [None], [[]], ["a", "a"], {}, {"a": 1}, {"$ne": None},
          "1e999", "NaN", "0000-00-00", "99999-01-01", "[", {"lat": "x", "lon": []}, {"lat": 1e300, "lon": -1e300}]  # fmt: skip
TYPES = ["text", "number", "bool", "email", "url", "editor", "date", "autodate", "select", "json", "relation", "file", "password", "geoPoint"]


def make(client, su, name, fields):
    rules = dict.fromkeys(("listRule", "viewRule", "createRule", "updateRule"), "")
    return client.post("/api/collections", headers=su, json={"name": name, "fields": fields, **rules})


def a_field(client, kind, name="v"):
    extra = {"select": {"values": ["a"]}, "autodate": {"onCreate": True}}.get(kind, {})
    if kind == "relation":
        extra = {"collectionId": "_pb_users_auth_"}
    return {"type": kind, "name": name, **extra}


@pytest.mark.parametrize("kind", TYPES)
def test_every_field_takes_every_wrong_value(client, su, kind):
    r = make(client, su, "things", [a_field(client, kind)])
    assert r.status_code == 200, r.text
    url = "/api/collections/things/records"
    first = client.post(url, json={} if kind != "password" else {"v": "secret-enough"})
    assert first.status_code == 200, first.text
    for value in VALUES:
        for method, key in (("POST", "v"), ("PATCH", "v"), ("PATCH", "v+"), ("PATCH", "+v"), ("PATCH", "v-")):
            path = url if method == "POST" else f"{url}/{first.json()['id']}"
            r = client.request(method, path, content=json.dumps({key: value}), headers={"Content-Type": "application/json"})
            assert r.status_code < 500, (method, key, value, r.text[:200])
    for query in ("", "?filter=v='a'", "?sort=v"):
        assert client.get(url + query).status_code < 500, query
    assert client.get(url).status_code == 200


@pytest.mark.parametrize("url", [
    "JaVaScRiPt://x.com/%0aalert(1)", " javascript://x.com", "java\tscript://x.com", "data://x.com/,<script>", "vbscript://x.com",
    "file:///etc/passwd", "https://good.com@evil.com", "https://evil.com#good.com", "https://evil.com?good.com", "https://good.com.evil.com",
    "https://evilgood.com", "//evil.com", "https:evil.com", "https://evil.com\\@good.com", "https://good.com\n.evil.com",
])  # fmt: skip
def test_a_url_field_refuses_dangerous_links_and_other_domains(client, su, url):
    assert make(client, su, "links", [{"type": "url", "name": "v", "onlyDomains": ["good.com"]}]).status_code == 200
    r = client.post("/api/collections/links/records", json={"v": url})
    assert r.status_code < 500, r.text[:200]
    stored = r.json().get("v", "") if r.status_code == 200 else ""
    host = stored.partition("://")[2].split("/")[0].split("?")[0].split("#")[0].rpartition("@")[2]
    assert not stored or (stored.startswith(("http://", "https://")) and host == "good.com"), stored


JUNK = [None, True, -1, 10**400, 2**63, "", "x" * 100_000, "\x00", [], [1], [None], {}, {"a": 1}, "false", 1.5]
SETTINGS = ["name", "type", "listRule", "createRule", "indexes", "fields", "viewQuery", "options"]
AUTH_SETTINGS = ["authRule", "manageRule", "authToken", "passwordAuth", "oauth2", "mfa", "otp", "authAlert", "verificationTemplate"]


@pytest.mark.parametrize("key", SETTINGS + AUTH_SETTINGS)
def test_a_collection_setting_takes_no_junk(client, su, key):
    for i, value in enumerate(JUNK):
        for kind in ("auth",) if key in AUTH_SETTINGS else ("base", "auth", "view"):
            body = {"name": f"c{kind}{i}", "type": kind, "viewQuery": "select id from users", key: value}
            r = client.post("/api/collections", headers=su | {"Content-Type": "application/json"}, content=json.dumps(body))
            assert r.status_code < 500, (kind, value, r.text[:200])
    assert client.get("/api/collections", headers=su, params={"perPage": 200}).status_code == 200


# the options that each type of field reads; the others are dropped before anything looks at them
OPTIONS = {
    "text": ["min", "max", "pattern", "autogeneratePattern", "primaryKey"],
    "number": ["min", "max", "onlyInt"],
    "bool": [],
    "email": ["onlyDomains", "exceptDomains"],
    "url": ["onlyDomains", "exceptDomains"],
    "editor": ["maxSize", "convertURLs"],
    "date": ["min", "max"],
    "autodate": ["onCreate", "onUpdate"],
    "select": ["values", "maxSelect"],
    "json": ["maxSize"],
    "relation": ["collectionId", "minSelect", "maxSelect", "cascadeDelete"],
    "file": ["maxSelect", "maxSize", "mimeTypes", "thumbs", "protected"],
    "password": ["min", "max", "pattern", "cost"],
    "geoPoint": [],
}


@pytest.mark.parametrize("kind", TYPES)
def test_a_field_setting_takes_no_junk(client, su, kind):
    base = a_field(client, kind)
    # the settings that all types share are checked in one place, so one type is enough
    keys = OPTIONS[kind] + (["name", "id", "type", "required", "hidden", "system"] if kind == "text" else ["required"])
    for key in keys:
        for value in JUNK:
            r = client.post("/api/collections", headers=su | {"Content-Type": "application/json"},
                            content=json.dumps({"name": "junk", "createRule": "", "fields": [base | {key: value}]}))  # fmt: skip
            assert r.status_code < 500, (key, value, r.text[:200])
            if r.status_code == 200:  # an accepted setting must not break writing or reading
                url = "/api/collections/junk/records"
                assert client.post(url, json={}).status_code < 500, (key, value)
                assert client.get(url, headers=su).status_code == 200, (key, value)
                assert client.delete("/api/collections/junk", headers=su).status_code == 204  # each one makes the next ones slower
