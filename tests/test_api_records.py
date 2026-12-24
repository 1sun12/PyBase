"""HTTP tests for /api/collections/{c}/records with the API rule semantics."""

import http.client
import json
import secrets

import pytest
from starlette.testclient import TestClient

from pybase.apis import new_asgi, new_router

PASSWORD = secrets.token_hex(8)  # random per run: the repo holds no credentials

@pytest.fixture
def posts(client, su, app, user_auth):
    client.post("/api/collections", headers=su, json={
        "name": "posts",
        "listRule": "public = true || owner = @request.auth.id",
        "viewRule": "public = true || owner = @request.auth.id",
        "createRule": "@request.auth.id != '' && owner = @request.auth.id",
        "updateRule": "owner = @request.auth.id",
        "deleteRule": None,
        "fields": [
            {"type": "text", "name": "title", "required": True},
            {"type": "bool", "name": "public"},
            {"type": "text", "name": "owner"},
            {"type": "text", "name": "secret", "hidden": True},
            {"type": "editor", "name": "body"},
        ],
    })  # fmt: skip
    a = app.records("posts").create({"title": "A", "public": True, "owner": "u2", "secret": "s"})
    b = app.records("posts").create({"title": "B", "public": False, "owner": "user00000000001"})
    c = app.records("posts").create({"title": "C", "public": False, "owner": "u2"})
    return {"a": a.id, "b": b.id, "c": c.id}


def titles(r):
    return sorted(i["title"] for i in r.json()["items"])


def test_list_applies_rule(client, su, posts, user_auth):
    url = "/api/collections/posts/records"
    assert titles(client.get(url)) == ["A"]
    assert titles(client.get(url, headers=user_auth)) == ["A", "B"]
    assert titles(client.get(url, headers=su)) == ["A", "B", "C"]
    body = client.get(url, params={"filter": "title != 'A'", "sort": "-title"}, headers=su).json()
    assert [i["title"] for i in body["items"]] == ["C", "B"] and body["totalItems"] == 2
    assert client.get(url, params={"filter": "@request.auth.id != ''"}).status_code == 403
    assert client.get(url, params={"filter": "nope = 1"}).status_code == 400


def test_hidden_fields(client, su, posts):
    url = f"/api/collections/posts/records/{posts['a']}"
    assert "secret" not in client.get(url).json()
    assert client.get(url, headers=su).json()["secret"] == "s"
    assert client.get("/api/collections/posts/records", params={"filter": "secret = 's'"}).status_code == 400


def test_view_rule_miss_is_404(client, posts):
    assert client.get(f"/api/collections/posts/records/{posts['a']}").status_code == 200
    r = client.get(f"/api/collections/posts/records/{posts['c']}")
    assert (r.status_code, r.json()["message"]) == (404, "The requested resource wasn't found.")
    assert client.get("/api/collections/nope/records").json()["message"] == "Missing collection context."
    assert client.post("/api/collections/nope/records", json={}).json()["message"] == "Missing or invalid collection context."


def test_record_json_shape(client, posts):
    rec = client.get(f"/api/collections/posts/records/{posts['a']}").json()
    assert rec["collectionName"] == "posts" and rec["collectionId"].startswith("pbc_")
    assert list(rec) == sorted(rec) and "expand" not in rec
    picked = client.get(f"/api/collections/posts/records/{posts['a']}", params={"fields": "id,title"}).json()
    assert picked == {"id": posts["a"], "title": "A"}


def test_create_rule(client, su, posts, user_auth):
    url = "/api/collections/posts/records"
    r = client.post(url, json={"title": "X", "owner": "user00000000001"})
    assert (r.status_code, r.json()["message"]) == (400, "Failed to create record.")  # guest fails the rule
    r = client.post(url, headers=user_auth, json={"title": "X", "owner": "someone-else"})
    assert r.status_code == 400
    r = client.post(url, headers=user_auth, json={"title": "X", "owner": "user00000000001", "secret": "ignored"})
    assert r.status_code == 200 and r.json()["title"] == "X"
    assert client.get(f"{url}/{r.json()['id']}", headers=su).json()["secret"] == ""  # hidden fields are dropped
    r = client.post(url, headers=user_auth, json={"owner": "user00000000001"})
    assert r.json()["data"]["title"]["code"] == "validation_required"


def test_update_rule(client, posts, user_auth):
    url = "/api/collections/posts/records"
    assert client.patch(f"{url}/{posts['a']}", headers=user_auth, json={"title": "no"}).status_code == 404
    r = client.patch(f"{url}/{posts['b']}", headers=user_auth, json={"title": "B2"})
    assert (r.status_code, r.json()["title"]) == (200, "B2")
    r = client.patch(f"{url}/{posts['b']}", headers=user_auth, json={"title": ""})
    assert (r.status_code, r.json()["message"]) == (400, "Failed to update record.")


def test_delete_is_superuser_only(client, su, posts, user_auth):
    url = f"/api/collections/posts/records/{posts['b']}"
    r = client.delete(url, headers=user_auth)
    assert (r.status_code, r.json()["message"]) == (403, "Only superusers can perform this action.")
    assert client.delete(url, headers=su).status_code == 204
    assert client.get(url, headers=su).status_code == 404


def test_the_order_of_relation_filters_does_not_matter(client, su, app):
    def make(name, *fields):
        r = client.post("/api/collections", headers=su, json={"name": name, "listRule": "", "fields": [{"type": "text", "name": "name"}, *fields]})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    orgs = make("orgs")
    authors = make("authors", {"type": "relation", "name": "org", "collectionId": orgs, "maxSelect": 1})
    make("books", {"type": "relation", "name": "author", "collectionId": authors, "maxSelect": 1})
    org = app.records("orgs").create({"name": "o"})
    author = app.records("authors").create({"name": "a", "org": org.id})
    app.records("books").create({"name": "b", "author": author.id})
    # "||", because some SQLite versions repair the join order themselves for "&&"
    for text in ("author.name = 'a' || author.org.name = 'o'", "author.org.name = 'o' || author.name = 'a'"):
        r = client.get("/api/collections/books/records", params={"filter": text})
        assert (r.status_code, len(r.json().get("items", []))) == (200, 1), text


def test_request_hooks(client, app, posts, user_auth):
    @app.on_records_list_request("posts")
    def only_first(e):
        e.records = e.records[:1]
        e.next()

    assert len(client.get("/api/collections/posts/records", headers=user_auth).json()["items"]) == 1


def test_auth_collection_form(client, su, app):
    url = "/api/collections/users/records"
    r = client.post(url, json={"email": "n@x.co", "password": PASSWORD})
    assert r.json()["data"]["passwordConfirm"]["code"] == "validation_required"
    r = client.post(url, json={"email": "n@x.co", "password": PASSWORD, "passwordConfirm": "nope"})
    assert r.json()["data"]["passwordConfirm"]["code"] == "validation_values_mismatch"
    r = client.post(url, json={"email": "n@x.co", "password": PASSWORD, "passwordConfirm": PASSWORD, "verified": True})
    assert r.json()["data"]["verified"]["code"] == "validation_values_mismatch"  # needs manage access
    r = client.post(url, json={"email": "n@x.co", "password": PASSWORD, "passwordConfirm": PASSWORD})
    assert r.status_code == 200
    created = r.json()
    assert "email" not in created and "password" not in created  # emailVisibility is off for strangers
    r = client.get(f"{url}/{created['id']}", headers=su).json()
    assert r["email"] == "n@x.co"  # superusers see it
    r = client.post(url, headers=su, json={"email": "v@x.co", "password": PASSWORD, "passwordConfirm": PASSWORD, "verified": True})
    assert r.json()["verified"] is True


def test_modifiers_over_http(client, su):
    client.post("/api/collections", headers=su, json={"name": "c", "fields": [{"type": "number", "name": "n"}]})
    rid = client.post("/api/collections/c/records", headers=su, json={"n": 1}).json()["id"]
    assert client.patch(f"/api/collections/c/records/{rid}", headers=su, json={"n+": 5}).json()["n"] == 6


@pytest.fixture
def tagged(client, su, app):
    r = client.post("/api/collections", headers=su, json={
        "name": "tagged", "listRule": "", "viewRule": "", "updateRule": "@request.body.tags:changed = false",
        "fields": [{"type": "text", "name": "title"}, {"type": "select", "name": "tags", "values": ["a", "b", "é"], "maxSelect": 3}],
    })  # fmt: skip
    assert r.status_code == 200, r.text
    return app.records("tagged").create({"tags": ["a", "é"]})


def test_unchanged_values_do_not_count_as_changed(client, tagged):
    url = f"/api/collections/tagged/records/{tagged.id}"
    assert client.patch(url, json={"title": "x", "tags": ["a", "é"]}).status_code == 200
    assert client.patch(url, json={"tags": ["b"]}).status_code == 404


def test_search_finds_other_letters_in_multi_value_fields(client, tagged):
    r = client.get("/api/collections/tagged/records", params={"filter": "tags ~ 'é'"})
    assert [i["id"] for i in r.json()["items"]] == [tagged.id]


def test_other_letters_in_json_fields(client, su):
    client.post("/api/collections", headers=su, json={
        "name": "noted", "listRule": "", "viewRule": "", "updateRule": "@request.body.data:changed = false && @request.body.data = data",
        "fields": [{"type": "text", "name": "title"}, {"type": "json", "name": "data"}],
    })  # fmt: skip
    url = "/api/collections/noted/records"
    for data in ({"name": "café"}, ["é"], '{"name":"é"}'):
        rid = client.post(url, headers=su, json={"data": data}).json()["id"]
        for op, count in (("~", 1), ("!~", 0)):
            assert client.get(url, params={"filter": f"id = '{rid}' && data {op} 'é'"}).json()["totalItems"] == count, (data, op)
        assert client.patch(f"{url}/{rid}", json={"title": "x", "data": data}).status_code == 200, data
        assert client.patch(f"{url}/{rid}", json={"data": ["è"]}).status_code == 404


def test_a_json_field_only_counts_as_changed_with_another_value(client, su):
    client.post("/api/collections", headers=su, json={
        "name": "noted", "updateRule": "@request.body.data:changed = false", "fields": [{"type": "json", "name": "data"}],
    })  # fmt: skip
    url = "/api/collections/noted/records"
    values = ["abc", "é", "", '"1"', 1, 1.5, 1e20, 0, True, False, None, {"b": 1, "a": "é"}, [1, "2"], ["1", 2], "[1, 2]", {}, []]
    for i, stored in enumerate(values):
        rid = client.post(url, headers=su, json={"data": stored}).json()["id"]
        for j, sent in enumerate(values):
            r = client.patch(f"{url}/{rid}", json={"data": sent})
            assert r.status_code == (200 if i == j else 404), (stored, sent)
    rid = client.post(url, headers=su, json={"data": "[1, 2]"}).json()["id"]
    assert client.patch(f"{url}/{rid}", json={"data": [1, 2]}).status_code == 200  # only the spaces differ


@pytest.mark.parametrize("body", [
    b'{"j": NaN}', b'{"j": {"a": Infinity}}', b'{"j": 1e999}', b'{"j": "\\ud800"}', b'{"j": "\xed\xa0\x80"}',
    b'{"j": ' + b"[" * 5000 + b"]" * 5000 + b"}",
    b'{"j": "[NaN]"}', b'{"j": "[1e999]"}', b'{"j": "[\\"\\\\ud800\\"]"}',
])  # fmt: skip
def test_json_that_cannot_be_sent_back_never_breaks_the_list(client, su, body):
    rules = dict.fromkeys(("listRule", "viewRule", "createRule"), "")
    client.post("/api/collections", headers=su, json={"name": "open", **rules, "fields": [{"type": "json", "name": "j"}]})
    url = "/api/collections/open/records"
    created = client.post(url, content=body, headers={"Content-Type": "application/json"})
    listed = client.get(url)
    assert listed.status_code == 200
    items = json.loads(listed.content, parse_constant=lambda c: pytest.fail(f"{c} is not JSON"))["items"]
    assert len(items) == (1 if created.status_code == 200 else 0)  # refused means not stored


def test_generated_join_names_cant_clash_with_collection_names(client, su, app):
    # the filter SQL names its joins after collections and fields; a collection could be named like one of them
    for name, rule in (("posts", ""), ("__collection_posts", '@collection.posts.title ?= "a"')):
        r = client.post("/api/collections", headers=su, json={"name": name, "listRule": rule, "fields": [{"type": "text", "name": "title"}]})
        assert r.status_code == 200, r.text
    app.records("posts").create({"title": "a"})
    app.records("__collection_posts").create({"title": "z"})
    r = client.get("/api/collections/__collection_posts/records")
    assert r.status_code == 200, r.text
    assert [i["title"] for i in r.json()["items"]] == ["z"]


@pytest.mark.parametrize("path, location", [
    # normal ones
    ("public/records/", "public/records"), ("public/records//", "public/records"), ("public/records/?filter=a%2Fb%26&x=/", "public/records?filter=a%2Fb%26&x=/"),
    ("public/records/a%20b%3Fc%23/", "public/records/a%20b%3Fc%23"), ("public/records/%C3%A9%25/", "public/records/%C3%A9%25"),
    # an encoded slash is a part of the name
    ("public/records/..%2F", None), ("public/records/%2e%2E%2f", None), ("public/records/.%2F", None), ("public/records/%2F", None),
    ("public/records/..%2F/", None), ("public/records/..%5C/", "public/records/..%5C"), ("public/records/..%5C%2F", None),
    ("public/records/%252e%252e%2F", None), ("public/records/%252e%252e%252F/", "public/records/%252e%252e%252F"),
])  # fmt: skip
def test_the_redirect_without_the_last_slash_leads_to_the_same_name(server, targets, su, path, location):
    base = "/api/collections/"
    for method in ("GET", "DELETE"):
        connection = http.client.HTTPConnection("127.0.0.1", server[1], timeout=5)  # it sends the address as it is
        connection.request(method, base + path, headers=su)
        r = connection.getresponse()
        # without a host, or a client behind an https proxy would be led to http
        assert (r.status, r.getheader("location")) == ((307, base + location) if location else (404, None))
        connection.close()


def test_a_redirect_never_leads_to_another_host(app):
    router = new_router()
    router.get("/{path:path}/")(lambda e: e.no_content())
    with TestClient(new_asgi(app, router)) as client:
        assert client.get("/a/b", follow_redirects=False).headers["location"] == "/a/b/"
        assert client.get("http://testserver//example.com", follow_redirects=False).status_code == 404
