"""Attack suite: requests at the same moment. All of them pass the rule before any of them has changed what it looks at."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

OWNER = "user00000000001"
AT_ONCE = 4


def make(client, su, name, fields, **rules):
    r = client.post("/api/collections", headers=su, json={"name": name, "fields": fields, **rules})
    assert r.status_code == 200, r.text


def together(app, action, send):
    """The status codes of requests that wait for each other in the request hook, so after their first check."""
    ready = threading.Barrier(AT_ONCE)

    def wait(e):
        ready.wait(10)
        return e.next()

    app.hooks[f"record_{action}_request"].bind_func(wait)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        return sorted(pool.map(send, range(AT_ONCE)))


@pytest.mark.parametrize("rule", ["stock > 0", "@request.body.stock >= 0"])
def test_stock_is_not_sold_twice(client, app, su, rule):
    make(client, su, "items", [{"type": "number", "name": "stock"}], updateRule=rule)
    item = app.records("items").create({"stock": 1})
    codes = together(app, "update", lambda _: client.patch(f"/api/collections/items/records/{item.id}", json={"stock-": 1}).status_code)
    assert codes == [200] + [404] * (AT_ONCE - 1)
    assert app.records("items").get(item.id).get("stock") == 0


def test_one_vote_stays_one_vote(client, app, su, user_auth):
    users = app.find_collection("users")["id"]
    fields = [{"type": "relation", "name": "user", "collectionId": users}]
    make(client, su, "votes", fields, createRule="user = @request.auth.id && @collection.votes.user != @request.auth.id")
    codes = together(app, "create", lambda _: client.post("/api/collections/votes/records", headers=user_auth, json={"user": OWNER}).status_code)
    assert codes == [200] + [400] * (AT_ONCE - 1)
    assert len(app.records("votes").all()) == 1


def meanwhile(app, action, change):
    """Another request ends after the first check of this one, and does ``change``."""

    def run(e):
        change()
        return e.next()

    app.hooks[f"record_{action}_request"].bind_func(run)


REFUSED = {"create": ("POST", 400), "update": ("PATCH", 404), "delete": ("DELETE", 404)}


@pytest.mark.parametrize("action", ["update", "delete"])
def test_a_record_that_was_just_closed_stays_as_it_is(client, app, su, action):
    make(client, su, "drafts", [{"type": "text", "name": "title"}, {"type": "bool", "name": "closed"}], updateRule="closed = false", deleteRule="closed = false")
    rec = app.records("drafts").create({"title": "a"})
    meanwhile(app, action, lambda: app.records("drafts").update(rec.id, {"closed": True}))
    method, status = REFUSED[action]
    r = client.request(method, f"/api/collections/drafts/records/{rec.id}", json={"title": "b"})
    assert r.status_code == status
    assert app.records("drafts").get(rec.id).get("title") == "a"


@pytest.mark.parametrize("loss", ["changed", "deleted"])
@pytest.mark.parametrize("action", REFUSED)
def test_rights_that_were_just_taken_away_no_longer_count(client, app, su, user_auth, action, loss):
    rule = "@request.auth.name = 'editor'"
    make(client, su, "pages", [{"type": "text", "name": "title"}], createRule=rule, updateRule=rule, deleteRule=rule)
    app.records("users").update(OWNER, {"name": "editor"})
    rec = app.records("pages").create({"title": "a"})
    users = app.records("users")
    meanwhile(app, action, lambda: users.update(OWNER, {"name": ""}) if loss == "changed" else app.delete(users.get(OWNER)))
    method, status = REFUSED[action]
    url = "/api/collections/pages/records" + ("" if action == "create" else f"/{rec.id}")
    assert client.request(method, url, headers=user_auth, json={"title": "b"}).status_code == status
    assert [r.get("title") for r in app.records("pages").all()] == ["a"]


def test_someone_who_just_stopped_managing_cannot_change_a_login(client, app, su, visitors):
    make(client, su, "managers", [{"type": "text", "name": "user"}])
    r = client.patch("/api/collections/users", headers=su, json={"updateRule": "", "manageRule": "@collection.managers.user ?= @request.auth.id"})
    assert r.status_code == 200, r.text
    manager = app.records("managers").create({"user": OWNER})
    before = app.records("users").get("user00000000002").get("email")
    meanwhile(app, "update", lambda: app.delete(manager))
    r = client.patch("/api/collections/users/records/user00000000002", headers=visitors["owner"], json={"email": "mine@example.com"})
    assert r.status_code == 404
    assert app.records("users").get("user00000000002").get("email") == before
