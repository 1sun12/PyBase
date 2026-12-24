"""Multipart and urlencoded bodies: value inference, and ``@jsonPayload``."""

import json

import pytest

from pybase.apis.router import infer_value

URL = "/api/collections/things/records"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""), ("true", True), ("false", False), ("12", 12), ("-3", -3), ("1.5", 1.5), ("-0.25", -0.25),
        ("0001", "0001"), ("1.50", "1.50"), ("0.0", "0.0"), ("1e5", "1e5"), ("-", "-"), ("12345678901234567890", "12345678901234567890"),
        ("True", "True"), ("abc", "abc"), ("1" + "0" * 23, 10**23),
    ],
)  # fmt: skip
def test_infer_value(raw, expected):
    assert infer_value(raw) == expected and type(infer_value(raw)) is type(expected)


@pytest.fixture
def things(client, su):
    r = client.post("/api/collections", headers=su, json={
        "name": "things", "listRule": "", "viewRule": "", "createRule": "", "updateRule": "",
        "fields": [
            {"type": "text", "name": "title"}, {"type": "number", "name": "rank"}, {"type": "bool", "name": "done"},
            {"type": "select", "name": "tags", "values": ["a", "b", "c"], "maxSelect": 3}, {"type": "json", "name": "meta"},
        ],
    })  # fmt: skip
    assert r.status_code == 200, r.text


def test_multipart_create_and_update(client, things):
    parts = [("title", "007"), ("rank", "4"), ("done", "true"), ("tags", "a"), ("tags", "b"),
             ("@jsonPayload", json.dumps({"meta": {"k": [1, 2]}})), ("@jsonPayload", json.dumps({"title": "from json"}))]  # fmt: skip
    r = client.post(URL, files=[(k, (None, v)) for k, v in parts])  # multipart, as the JS SDK sends with files
    assert r.status_code == 200, r.text
    rec = r.json()
    assert (rec["title"], rec["rank"], rec["done"], rec["tags"], rec["meta"]) == ("from json", 4, True, ["a", "b"], {"k": [1, 2]})
    r = client.patch(f"{URL}/{rec['id']}", files={"rank+": (None, "2"), "tags-": (None, "a")})
    assert (r.json()["rank"], r.json()["tags"]) == (6, ["b"])  # modifiers work in forms too


def test_urlencoded(client, things):
    r = client.post(URL, data={"title": "007", "rank": "3"})  # httpx sends this as x-www-form-urlencoded
    assert r.status_code == 200, r.text
    assert (r.json()["title"], r.json()["rank"]) == ("007", 3)  # "007" stays a string, so no number is lost


def test_large_values(client, things):
    text = "x" * (2 << 20)  # over the form parser's own default of 1 MiB per part
    r = client.post(URL, files={"@jsonPayload": (None, json.dumps({"meta": text[: 900 << 10]})), "other": (None, text)})
    assert r.status_code == 200, r.text[:200]


def test_bad_payloads(client, things):
    r = client.post(URL, files={"@jsonPayload": ("a.txt", b"{}", "text/plain")})  # a file isn't a payload
    assert (r.status_code, r.json()["message"]) == (400, "Failed to read the submitted data.")
    r = client.post(URL, files={"@jsonPayload": (None, "{not json")})
    assert (r.status_code, r.json()["message"]) == (400, "Failed to read the submitted data.")
