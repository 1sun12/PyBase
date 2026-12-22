"""Attack suite: changing records you may not change. An attack works when a stored row changes that shouldn't have."""

import itertools
import json
import secrets

import pytest

OWNER = "user00000000001"
OTHER = "user00000000002"
VISITORS = ["guest", "owner", "other", "staff", "superuser"]
FILTER = "owner = @request.auth.id"
RULES = {"null": None, "empty": "", "filter": FILTER}
WRITES = ("createRule", "updateRule", "deleteRule")
WAYS = ["json", "form", "batch", "batch-form"]


def rows(app, table):
    return [dict(r) for r in app.db.reader().execute(f"SELECT * FROM `{table}` ORDER BY `id`")]


def make(client, su, name, fields, **rules):
    r = client.post("/api/collections", headers=su, json={"name": name, "fields": fields, **rules})
    assert r.status_code == 200, r.text
    return r.json()


def things(app, client, su, **rules):
    users = app.find_collection("users")["id"]
    fields = [
        {"type": "text", "name": "title"},
        {"type": "text", "name": "secret", "hidden": True},
        {"type": "number", "name": "score", "hidden": True},
        {"type": "select", "name": "tags", "values": ["a", "b"], "maxSelect": 2, "hidden": True},
        {"type": "relation", "name": "owner", "collectionId": users},
        {"type": "file", "name": "doc"},
        {"type": "autodate", "name": "created", "onCreate": True},
    ]
    make(client, su, "things", fields, listRule="", viewRule="", **rules)
    app.save_settings({"batch": {"enabled": True, "maxRequests": 10}})


def send(client, headers, way, method, url, body=None):
    """One write as JSON, a form, or the only request of a batch (itself JSON or a form)."""
    if way == "json":
        return client.request(method, url, headers=headers, json=body)
    if way == "form":
        return client.request(method, url, headers=headers, data=body)
    batch = json.dumps({"requests": [{"method": method, "url": url, "body": body or {}}]})
    if way == "batch":
        return client.post("/api/batch", headers=headers | {"Content-Type": "application/json"}, content=batch)
    return client.post("/api/batch", headers=headers, data={"@jsonPayload": batch})


def allowed(rule, visitor):
    return visitor == "superuser" or rule == "empty" or (rule == "filter" and visitor == "owner")


# one app per rule and visitor: one per action and way too is too slow
@pytest.mark.parametrize("rule", RULES)
@pytest.mark.parametrize("visitor", VISITORS)
def test_only_the_rules_let_a_record_change(app, client, visitors, visitor, rule):
    things(app, client, visitors["superuser"], **dict.fromkeys(WRITES, RULES[rule]))
    url = "/api/collections/things/records"
    for action, way in itertools.product(("create", "update", "delete"), WAYS):
        rec = app.records("things").create({"title": "old", "owner": OWNER})
        before = rows(app, "things")
        method, target, body = {
            "create": ("POST", url, {"title": "new", "owner": OWNER}),
            "update": ("PATCH", f"{url}/{rec.id}", {"title": "new"}),
            "delete": ("DELETE", f"{url}/{rec.id}", None),
        }[action]
        r = send(client, visitors[visitor], way, method, target, body)
        assert (rows(app, "things") != before) == allowed(rule, visitor), (action, way, r.text)
        assert (r.status_code < 300) == allowed(rule, visitor), (action, way, r.text)


@pytest.mark.parametrize("rule", [None, "@request.auth.collectionName = 'staff'"])  # "" is refused
@pytest.mark.parametrize("visitor", VISITORS)
def test_only_the_manage_rule_changes_login_fields_of_others(app, client, visitors, visitor, rule):
    su = visitors["superuser"]
    r = client.patch("/api/collections/users", headers=su, json={"updateRule": "", "manageRule": rule})
    assert r.status_code == 200, r.text
    before = rows(app, "users")
    password = secrets.token_hex(8)
    body = {"email": f"{secrets.token_hex(6)}@example.com", "verified": True, "password": password, "passwordConfirm": password}
    r = client.patch(f"/api/collections/users/records/{OWNER}", headers=visitors[visitor], json=body)
    may = visitor == "superuser" or (visitor == "staff" and bool(rule))
    assert (rows(app, "users") != before) == may, r.text


def login_fields(app):
    keep = ("id", "email", "verified", "password", "tokenKey", "created")
    return [{k: r[k] for k in keep} for r in rows(app, "users")]


def takeovers():
    password = secrets.token_hex(8)
    yield {"verified": True}
    yield {"tokenKey": "x" * 50}
    yield {"tokenKey+": "x" * 30}
    yield {"+tokenKey": "x" * 30}
    yield {"tokenKey:autogenerate": ""}
    yield {"email": f"{secrets.token_hex(6)}@example.com"}
    yield {"password": password, "passwordConfirm": password}
    yield {"password": password, "passwordConfirm": password, "oldPassword": "wrong-" + password}
    yield {"id": "user00000000009"}
    yield {"created": "2000-01-01 00:00:00.000Z"}
    yield {"collectionId": "_pb_users_auth_x", "collectionName": "_superusers"}


@pytest.mark.parametrize("visitor", ["owner", "other", "guest", "staff"])
def test_nobody_becomes_someone_else(app, client, visitors, visitor):
    app.save_settings({"batch": {"enabled": True, "maxRequests": 10}})
    before = login_fields(app)
    url = f"/api/collections/users/records/{OWNER}"
    for way, body in itertools.product([*WAYS, "payload"], list(takeovers())):
        if way == "payload":
            r = client.patch(url, headers=visitors[visitor], data={"@jsonPayload": json.dumps(body)})
        else:
            r = send(client, visitors[visitor], way, "PATCH", url, body)
        assert login_fields(app) == before, (way, body, r.text)


def test_signing_up_cannot_choose_what_the_server_decides(app, client):
    for extra in ({"verified": True}, {"tokenKey": "x" * 50}, {"created": "2000-01-01 00:00:00.000Z"}):
        password = secrets.token_hex(8)
        body = {"email": f"{secrets.token_hex(6)}@example.com", "password": password, "passwordConfirm": password, **extra}
        r = client.post("/api/collections/users/records", json=body)
        for row in rows(app, "users"):
            assert not row["verified"] and row["tokenKey"] != "x" * 50 and not row["created"].startswith("2000"), (extra, r.text)


HIDDEN = [("secret", "stolen"), ("secret+", "stolen"), ("+secret", "stolen"), ("secret:autogenerate", "stolen"),
          ("score", 9), ("score+", 9), ("+score", 9), ("score-", 9), ("tags", "b"), ("tags+", "b"), ("+tags", "b"), ("tags-", "a")]  # fmt: skip


@pytest.mark.parametrize("way", WAYS)
def test_hidden_fields_are_not_written(app, client, visitors, way):
    things(app, client, visitors["superuser"], **dict.fromkeys(WRITES, ""))
    rec = app.records("things").create({"secret": "keep", "score": 5, "tags": ["a"]})
    url = "/api/collections/things/records"
    for key, value in HIDDEN:
        send(client, {}, way, "PATCH", f"{url}/{rec.id}", {key: value})
        send(client, {}, way, "POST", url, {key: value})
        stored = {r["id"]: (r["secret"], r["score"], r["tags"]) for r in rows(app, "things")}
        assert stored.pop(rec.id) == ("keep", 5, '["a"]'), key
        assert set(stored.values()) <= {("", 0, "[]")}, key


def giveaways():
    bodies = [{"owner": o} for o in (OTHER, [OWNER, OTHER], [OTHER, OWNER])]
    return bodies + [{"owner": OWNER, "owner+": OTHER}, {"owner": OWNER, "+owner": OTHER}, {"owner": OWNER, "owner-": OWNER}]


@pytest.mark.parametrize("rule", [FILTER, "@request.body.owner = @request.auth.id"])
def test_a_new_record_is_stored_with_the_owner_the_rule_saw(app, client, visitors, rule):
    things(app, client, visitors["superuser"], createRule=rule)
    url = "/api/collections/things/records"
    for body in giveaways():
        client.post(url, headers=visitors["owner"], json=body)
        client.post(url, headers=visitors["owner"], data={"owner": OWNER, "@jsonPayload": json.dumps(body)})
    assert {r["owner"] for r in rows(app, "things")} <= {OWNER}


# an update resolves modifiers a second time while saving, so it's attacked on its own
@pytest.mark.parametrize("rule", ["@request.body.owner = @request.auth.id", FILTER + " && @request.body.owner:isset = false"])
def test_a_record_cannot_be_given_away_by_an_update(app, client, visitors, rule):
    things(app, client, visitors["superuser"], updateRule=rule)
    for body in [*giveaways(), {"owner+": OTHER}]:
        rec = app.records("things").create({"owner": OWNER})
        url = f"/api/collections/things/records/{rec.id}"
        r = client.patch(url, headers=visitors["owner"], json=body)
        assert app.records("things").get(rec.id).get("owner") != OTHER, (body, r.text)
        r = client.patch(url, headers=visitors["owner"], data={"owner": OWNER, "@jsonPayload": json.dumps(body)})
        assert app.records("things").get(rec.id).get("owner") != OTHER, (body, r.text)


def test_writing_does_not_show_or_change_unreadable_records(app, client, visitors):
    su = visitors["superuser"]
    closed = make(client, su, "closed", [{"type": "text", "name": "title"}])
    make(client, su, "public", [{"type": "relation", "name": "next", "collectionId": closed["id"]}], createRule="", deleteRule="")
    hidden = app.records("closed").create({"title": secrets.token_hex(8)})
    before = rows(app, "closed")
    r = client.post("/api/collections/public/records?expand=next", json={"next": hidden.id})
    assert r.status_code == 200 and hidden.get("title") not in r.text
    assert client.delete(f"/api/collections/public/records/{r.json()['id']}").status_code == 204
    assert rows(app, "closed") == before


def test_a_cascade_only_starts_from_a_delete_that_is_allowed(app, client, visitors):
    su = visitors["superuser"]
    parent = make(client, su, "parent", [{"type": "text", "name": "title"}], deleteRule=None)
    make(client, su, "child", [{"type": "relation", "name": "up", "collectionId": parent["id"], "cascadeDelete": True, "required": True}])
    top = app.records("parent").create({"title": "t"})
    app.records("child").create({"up": top.id})
    for visitor in ("guest", "owner"):
        assert client.delete(f"/api/collections/parent/records/{top.id}", headers=visitors[visitor]).status_code == 403
    assert len(rows(app, "parent")) == len(rows(app, "child")) == 1


def files_in(app):
    return sorted(p for p in (app.data_dir / "storage").rglob("*") if p.is_file())


def test_a_refused_batch_leaves_no_rows_and_no_files(app, client, visitors):
    things(app, client, visitors["superuser"], createRule="", updateRule=FILTER)
    mine = app.records("things").create({"title": "old", "owner": OWNER})
    theirs = app.records("things").create({"title": "old", "owner": OTHER})
    url = "/api/collections/things/records"
    before, files = rows(app, "things"), files_in(app)
    batch = [
        {"method": "POST", "url": url, "body": {"title": "new"}},
        {"method": "PATCH", "url": f"{url}/{mine.id}", "body": {"title": "new"}},
        {"method": "PATCH", "url": f"{url}/{theirs.id}", "body": {"title": "new"}},
    ]
    r = client.post(
        "/api/batch",
        headers=visitors["owner"],
        data={"@jsonPayload": json.dumps({"requests": batch})},
        files={"requests.0.doc": ("a.txt", b"x"), "requests.1.doc": ("b.txt", b"y")},
    )
    assert r.status_code == 400 and "2" in r.json()["data"]["requests"]
    assert rows(app, "things") == before and files_in(app) == files


SUPERUSER_ROUTES = [
    ("GET", "/api/collections"),
    ("POST", "/api/collections"),
    ("GET", "/api/collections/users"),
    ("PATCH", "/api/collections/users"),
    ("DELETE", "/api/collections/users"),
    ("DELETE", "/api/collections/users/truncate"),
    ("PUT", "/api/collections/import"),
    ("GET", "/api/collections/meta/scaffolds"),
    ("GET", "/api/collections/meta/oauth2-providers"),
    ("POST", "/api/collections/meta/dry-run-view"),
    ("GET", "/api/settings"),
    ("PATCH", "/api/settings"),
    ("POST", "/api/settings/test/email"),
    ("POST", f"/api/collections/users/impersonate/{OWNER}"),
]


@pytest.mark.parametrize("visitor", ["guest", "owner", "other", "staff"])
def test_superuser_routes_refuse_everyone_else(app, client, visitors, visitor):
    state = lambda: (rows(app, "_collections"), rows(app, "_params"), rows(app, "users"))  # noqa: E731
    before = state()
    body = {"name": "x", "collections": [{"name": "x"}], "query": "select 1 as id", "email": "a@example.com", "template": "verification"}
    for method, url in SUPERUSER_ROUTES:
        r = client.request(method, url, headers=visitors[visitor], json=body)
        assert r.status_code == (401 if visitor == "guest" else 403), (method, url, r.text)
        assert state() == before, (method, url)
