"""HTTP tests for the app skeleton and the collections API, checked against the expected responses."""

import secrets
import threading
import time
from types import NoneType

import pytest

from pybase.apis import new_asgi
from pybase.core import collection as C
from pybase.core.fields import DEFAULTS


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.text == '{"message":"API is healthy.","code":200,"data":{}}'


def test_security_headers_and_cors(client):
    r = client.get("/api/health", headers={"Origin": "http://example.com"})
    assert r.headers["access-control-allow-origin"] == "*"
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-xss-protection"] == "1; mode=block"
    assert r.headers["cross-origin-opener-policy"] == "same-origin"


def test_cors_preflight(client):
    r = client.options(
        "/api/collections",
        headers={"Origin": "http://x.com", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization"},
    )
    assert r.status_code == 204
    assert r.headers["access-control-allow-methods"] == "GET,HEAD,PUT,PATCH,POST,DELETE"
    assert r.headers["access-control-allow-headers"] == "authorization"


def test_headers_with_other_bytes(app):
    import asyncio

    asgi = new_asgi(app)

    def call(method, *headers):  # the test client can't send such headers
        async def run():
            sent = []

            async def receive():
                return {"type": "http.request", "body": b""}

            async def send(message):
                sent.append(message)

            scope = {"type": "http", "method": method, "path": "/api/health", "query_string": b"", "headers": list(headers), "client": ("127.0.0.1", 1)}
            await asgi(scope, receive, send)
            return sent[0]["status"], dict(sent[0]["headers"])

        return asyncio.run(run())

    for name in (b"x-a", b"origin", b"authorization", b"content-type", b"content-length"):
        assert call("GET", (name, b"\xff")) == call("GET", (name, b"x")), name  # a 401 for a bad token, else a 200
    status, headers = call("OPTIONS", (b"origin", b"\xff"), (b"access-control-request-headers", b"x-\xff"))
    assert status == 204 and headers[b"access-control-allow-headers"] == b"x-\xff"


def test_unknown_route_and_method_are_404(client):
    expected = {"data": {}, "message": "The requested resource wasn't found.", "status": 404}
    assert client.get("/api/nope").json() == expected
    r = client.put("/api/health")
    assert (r.status_code, r.json()) == (404, expected)


def test_an_error_in_a_custom_route_is_a_500_and_logged(app, caplog):
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi, new_router

    router = new_router()
    router.get("/broken")(lambda e: {}["missing"])
    router.get("/no-record")(lambda e: app.records("users").get("missing"))
    with TestClient(new_asgi(app, router)) as c:
        assert c.get("/no-record").status_code == 404
        assert not [r for r in caplog.records if r.levelname == "ERROR"]
        assert c.get("/broken").status_code == 500
    assert [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]


def test_a_refused_delete_in_a_custom_route_is_a_400(app):
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi, new_router
    from pybase.core import collection as C

    with app.db.write() as tx:
        posts = C.new_collection("base", "posts")
        C.save(tx, posts, auto_id=True)
        comments = C.new_collection("base", "comments")
        C.bind(comments, {"fields": [{"type": "relation", "name": "post", "collectionId": posts["id"], "maxSelect": 1, "required": True}]})
        C.save(tx, comments, auto_id=True)
    post = app.records("posts").create({})
    app.records("comments").create({"post": post.id})
    router = new_router()
    router.delete("/post")(lambda e: app.records("posts").delete(post.id))
    with TestClient(new_asgi(app, router)) as c:
        assert c.delete("/post").status_code == 400


def test_body_limit(client, su):
    r = client.post("/api/collections", headers=su | {"Content-Length": str(33 << 20)}, content=b"{}")
    assert r.status_code == 413
    assert r.json() == {"data": {}, "message": "Request entity too large.", "status": 413}


def test_a_route_that_is_never_called_gives_a_warning(app, caplog):
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi, new_router

    router = new_router()
    router.get("/api/health")(lambda e: e.json(200, {"mine": True}))
    with TestClient(new_asgi(app, router)) as c:
        assert c.get("/api/health").status_code == 200
    assert [r for r in caplog.records if r.levelname == "WARNING" and "/api/health" in r.getMessage()]


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/collections"),
        ("POST", "/api/collections"),
        ("GET", "/api/collections/users"),
        ("PATCH", "/api/collections/users"),
        ("DELETE", "/api/collections/users"),
        ("DELETE", "/api/collections/users/truncate"),
        ("GET", "/api/collections/meta/scaffolds"),
    ],
)
def test_superuser_guard(client, user_auth, method, path):
    r = client.request(method, path)
    assert (r.status_code, r.json()["message"]) == (401, "The request requires valid record authorization token.")
    r = client.request(method, path, headers=user_auth)
    assert (r.status_code, r.json()["message"]) == (403, "The authorized record is not allowed to perform this action.")
    assert r.json()["data"] == {}


def test_list_and_view(client, su):
    r = client.get("/api/collections", headers=su, params={"perPage": 2, "sort": "-name"})
    body = r.json()
    assert list(body) == ["items", "page", "perPage", "totalItems", "totalPages"]
    assert (body["page"], body["perPage"], body["totalItems"], body["totalPages"]) == (1, 2, 6, 3)
    assert [c["name"] for c in body["items"]] == ["users", "_superusers"]
    body = client.get("/api/collections", headers=su, params={"skipTotal": 1, "perPage": 5000}).json()
    assert (body["perPage"], body["totalItems"], body["totalPages"]) == (1000, -1, -1)
    assert client.get("/api/collections", headers=su, params={"sort": "fields"}).status_code == 400
    assert client.get("/api/collections", headers=su, params={"page": "x"}).status_code == 400

    users = client.get("/api/collections/users", headers=su).json()
    assert users["id"] == "_pb_users_auth_" and "secret" not in users["authToken"]
    assert client.get("/api/collections/_pb_users_auth_", headers=su).json()["name"] == "users"
    assert client.get("/api/collections/missing", headers=su).status_code == 404


def test_create_update_delete(client, su):
    r = client.post("/api/collections", headers=su, json={"name": "posts", "fields": [{"type": "text", "name": "title"}]})
    assert r.status_code == 200
    posts = r.json()
    assert posts["id"].startswith("pbc_") and [f["name"] for f in posts["fields"]] == ["id", "title"]

    r = client.patch("/api/collections/posts", headers=su, json={"listRule": "", "name": "articles"})
    assert (r.status_code, r.json()["listRule"], r.json()["name"]) == (200, "", "articles")

    assert client.delete("/api/collections/articles/truncate", headers=su).status_code == 204
    assert client.delete("/api/collections/articles", headers=su).status_code == 204
    assert client.get("/api/collections/articles", headers=su).status_code == 404


def test_create_validation_error_shape(client, su):
    r = client.post("/api/collections", headers=su, json={"name": "users"})
    assert r.status_code == 400
    assert r.json() == {
        "data": {"name": {"code": "validation_collection_name_exists", "message": "Collection name must be unique (case insensitive)."}},
        "message": "Failed to create collection.",
        "status": 400,
    }


def test_bad_bodies(client, su):
    r = client.post("/api/collections", headers=su, content=b"{nope", )
    assert r.json()["message"] == "Failed to load the collection type data due to invalid formatting."
    r = client.post("/api/collections", headers=su, json={"name": "x", "fields": "nope"})
    assert r.json()["message"] == "Failed to load the submitted data due to invalid formatting."
    r = client.patch("/api/collections/users", headers=su, json={"listRule": 5})
    assert r.json()["message"] == "Failed to load the submitted data due to invalid formatting."


def test_delete_errors(client, su):
    assert client.delete("/api/collections/_superusers", headers=su).json()["message"] == "Failed to delete collection."
    client.post("/api/collections", headers=su, json={"name": "a"})
    a = client.get("/api/collections/a", headers=su).json()
    client.post("/api/collections", headers=su, json={"name": "b", "fields": [{"type": "relation", "name": "r", "collectionId": a["id"]}]})
    r = client.delete("/api/collections/a", headers=su)
    assert r.json()["message"] == "Failed to delete collection probably due to existing reference in b."


def test_scaffolds(client, su):
    body = client.get("/api/collections/meta/scaffolds", headers=su).json()
    assert list(body) == ["auth", "base", "view"]
    assert body["base"]["id"] == "" and body["base"]["name"] == ""
    assert [f["id"] for f in body["base"]["fields"]] == ["text3208210256"]
    assert body["view"]["fields"] == [] and body["view"]["viewQuery"] == ""
    assert len(body["auth"]["indexes"]) == 2 and "ON ``" in body["auth"]["indexes"][0]


def test_list_filter(client, su):
    body = client.get("/api/collections", headers=su, params={"filter": "system = false && name ~ 'user'"}).json()
    assert [c["name"] for c in body["items"]] == ["users"]
    assert client.get("/api/collections", headers=su, params={"filter": "fields ~ 'x'"}).status_code == 400  # not filterable
    assert client.get("/api/collections", headers=su, params={"filter": "name ="}).status_code == 400


def test_body_cannot_pick_another_collection(client, su):
    """`id` and `created` in the body must never decide which stored collection is written."""
    fields = [{"type": "text", "name": "title"}]
    a, b = (client.post("/api/collections", headers=su, json={"name": n, "fields": fields}).json() for n in ("aaa", "bbb"))
    r = client.post("/api/collections", headers=su, json={"id": b["id"], "name": "new", "created": b["created"]})
    assert (r.status_code, r.json()["data"]["id"]["code"]) == (400, "validation_invalid_or_existing_id")
    r = client.patch("/api/collections/aaa", headers=su, json={"id": b["id"], "name": "bbb", "fields": []})
    assert (r.status_code, r.json()["message"]) == (400, "Failed to update collection.")
    assert r.json()["data"]["id"]["code"] == "validation_values_mismatch"
    assert client.get("/api/collections/bbb", headers=su).json() == b
    assert client.get("/api/collections/aaa", headers=su).json() == a
    # an exported collection can be sent back as it is, and recreated elsewhere with its id and dates
    assert client.patch("/api/collections/aaa", headers=su, json=a).status_code == 200
    r = client.post("/api/collections", headers=su, json=a | {"id": "other", "name": "other"})
    assert (r.status_code, r.json()["id"]) == (200, "other")


@pytest.mark.parametrize("body, key", [
    ({"authRule": None}, "authRule"),
    ({"manageRule": "id != ''"}, "manageRule"),
    ({"passwordAuth": {"identityFields": []}}, "passwordAuth"),
    ({"authToken": {"duration": 0}}, "authToken"),
    ({"authToken": {"duration": 10**12}}, "authToken"),
    ({"authToken": {"secret": ""}}, "authToken"),
])  # fmt: skip
def test_superusers_cannot_be_locked_out(client, su, body, key):
    r = client.patch("/api/collections/_superusers", headers=su, json=body)
    assert (r.status_code, list(r.json()["data"])) == (400, [key])
    assert client.get("/api/collections", headers=su).status_code == 200


def test_superusers_keep_password_login(client, su):
    r = client.patch("/api/collections/_superusers", headers=su, json={"passwordAuth": {"enabled": False}, "oauth2": {"enabled": True}})
    assert (r.status_code, r.json()["passwordAuth"]["enabled"], r.json()["oauth2"]["enabled"]) == (200, True, False)


def test_field_settings_are_type_checked(client, su):
    client.post("/api/collections", headers=su, json={"name": "stored"})
    for type, settings in DEFAULTS.items():
        for key, default in settings.items():
            wrong = {bool: ["false", 1], int: ["1", 1.5, True], str: [1], list: ["a", [1]], NoneType: ["1", True]}[default.__class__]
            for value in wrong:
                fields = {"fields": [{"name": "f", "type": type, key: value}]}
                for r in (
                    client.post("/api/collections", headers=su, json={"name": "new"} | fields),
                    client.patch("/api/collections/stored", headers=su, json=fields),
                    client.put("/api/collections/import", headers=su, json={"collections": [{"name": "new"} | fields]}),
                ):
                    # refused for its type, not by a later check
                    text = r.json()["message"] + str(r.json()["data"])
                    assert r.status_code == 400 and ("invalid formatting" in text or "Invalid type for" in text), (type, key, value, text)
    nulls = {"name": "f", "type": "number", **dict.fromkeys(DEFAULTS["number"])}
    r = client.post("/api/collections", headers=su, json={"name": "nulls", "fields": [nulls]})
    assert r.status_code == 200 and r.json()["fields"][1].items() >= DEFAULTS["number"].items()


def test_children_are_kept_without_cascade_delete(client, su):
    parents = client.post("/api/collections", headers=su, json={"name": "parents"}).json()

    def children(cascade):
        field = {"type": "relation", "name": "parent", "collectionId": parents["id"], "maxSelect": 1, "cascadeDelete": cascade}
        return client.post("/api/collections", headers=su, json={"name": "children", "fields": [field]}).status_code

    assert [children("false"), children(False)] == [400, 200]
    parent = client.post("/api/collections/parents/records", headers=su, json={}).json()["id"]
    child = client.post("/api/collections/children/records", headers=su, json={"parent": parent}).json()["id"]
    assert client.delete(f"/api/collections/parents/records/{parent}", headers=su).status_code == 204
    assert client.get(f"/api/collections/children/records/{child}", headers=su).json()["parent"] == ""


@pytest.mark.parametrize("body", [
    {"authToken": {"duration": "abc"}}, {"authToken": 5}, {"passwordAuth": {"enabled": "no"}},
    {"passwordAuth": {"identityFields": [1]}}, {"oauth2": {"providers": ["x"]}}, {"authRule": 5},
])  # fmt: skip
def test_auth_options_are_type_checked(client, su, body):
    r = client.patch("/api/collections/users", headers=su, json=body)
    assert (r.status_code, r.json()["message"]) == (400, "Failed to load the submitted data due to invalid formatting.")
    assert client.get("/api/collections", headers=su).status_code == 200


def test_deleting_an_auth_collection_deletes_its_login_rows(client, su, app):
    # a collection recreated under the same name gets the same id, and old rows would break its logins
    r = client.post("/api/collections", headers=su, json={"name": "members", "type": "auth", "otp": {"enabled": True}})
    assert r.status_code == 200, r.text
    col = r.json()["id"]
    m = app.records("members").create({"email": "ann@x.com", "password": secrets.token_hex(8)})
    with app.db.write() as tx:
        for table in ("_otps", "_mfas", "_authOrigins", "_externalAuths"):
            tx.execute(f"INSERT INTO `{table}` (`id`, `collectionRef`, `recordRef`) VALUES (?, ?, ?)", (secrets.token_hex(7), col, m.id))
    assert client.delete("/api/collections/members", headers=su).status_code == 204
    for table in ("_otps", "_mfas", "_authOrigins", "_externalAuths"):
        assert app.db.conn().execute(f"SELECT count(*) FROM `{table}` WHERE `collectionRef` = ?", (col,)).fetchone()[0] == 0, table


@pytest.mark.parametrize("name", ["_externalAuths", "_authOrigins"])
def test_the_unique_indexes_of_logins_stay(client, app, su, name):
    indexes = app.find_collection(name)["indexes"]
    plain = [sql.replace("UNIQUE ", "") for sql in indexes]
    partial = [sql + " WHERE 1 = 0" for sql in indexes]
    fewer = [sql.replace(", recordRef", "") for sql in indexes]
    for bad in ([], indexes[1:], plain, partial, fewer):
        r = client.patch(f"/api/collections/{name}", headers=su, json={"indexes": bad})
        assert (r.status_code, list(r.json()["data"])) == (400, ["indexes"]), bad
        r = client.put("/api/collections/import", headers=su, json={"collections": [{"name": name, "indexes": bad}]})
        assert r.status_code == 400, bad
    assert app.find_collection(name)["indexes"] == indexes
    extra = [*indexes, f"CREATE INDEX extra ON {name} (created)"]  # others can come and go
    for good in (extra, indexes):
        assert client.patch(f"/api/collections/{name}", headers=su, json={"indexes": good}).status_code == 200


def test_an_update_keeps_a_field_that_was_added_while_it_waited(app, client, su):
    title, body = {"type": "text", "name": "title"}, {"type": "text", "name": "body"}
    fields = client.post("/api/collections", headers=su, json={"name": "posts", "fields": [title]}).json()["fields"]
    answers = []
    update = threading.Thread(target=lambda: answers.append(client.patch("/api/collections/posts", headers=su, json={"listRule": ""})))
    with app.db.write() as tx:
        update.start()
        time.sleep(0.3)  # until it waits for the lock
        col = C.find(tx, "posts")
        C.bind(col, {"fields": [*fields, body]})
        C.save(tx, col)
        rec = app.records("posts").create({"title": "a", "body": "b"})
    update.join()
    assert answers[0].status_code == 200, answers[0].text
    assert app.records("posts").get(rec.id).get("body") == "b"


def test_the_last_saved_settings_are_used(app):
    def save_newer():  # after the older ones are committed, but before they are used
        other = threading.Thread(target=app.save_settings, args=({"meta": {"appName": "newer"}},))
        other.start()
        other.join()

    with app.db.write():
        app.db.after_commit(save_newer)
        app.save_settings({"meta": {"appName": "older"}})
    assert app.settings["meta"]["appName"] == "newer"
