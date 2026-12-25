"""``?expand=``: single, multiple, nested and back relations, under the related view rules."""

import json
from urllib.parse import quote

import pytest

from pybase.core import expand
from pybase.tools.subscriptions import Client


@pytest.fixture
def data(client, su, app):
    def make(body):
        r = client.post("/api/collections", headers=su, json=body)
        assert r.status_code == 200, r.text
        return r.json()["id"]

    authors = make({"name": "authors", "viewRule": "public = true", "fields": [
        {"type": "text", "name": "name"}, {"type": "bool", "name": "public"}]})
    vault = make({"name": "vault", "fields": [{"type": "text", "name": "name"}]})  # viewRule nil: superusers only
    make({"name": "posts", "listRule": "", "viewRule": "", "fields": [
        {"type": "text", "name": "title"},
        {"type": "relation", "name": "author", "collectionId": authors},
        {"type": "relation", "name": "coauthors", "collectionId": authors, "maxSelect": 5},
        {"type": "relation", "name": "secret", "collectionId": vault}]})
    posts = app.find_collection("posts")["id"]
    make({"name": "comments", "listRule": "", "viewRule": "", "fields": [
        {"type": "text", "name": "body"}, {"type": "relation", "name": "post", "collectionId": posts}]})
    ann = app.records("authors").create({"name": "ann", "public": True})
    bob = app.records("authors").create({"name": "bob", "public": False})
    cy = app.records("authors").create({"name": "cy", "public": True})
    v = app.records("vault").create({"name": "gold"})
    p = app.records("posts").create({"title": "p1", "author": ann.id, "coauthors": [cy.id, bob.id, ann.id], "secret": v.id})
    bare = app.records("posts").create({"title": "p2"})
    c1 = app.records("comments").create({"body": "c1", "post": p.id})
    c2 = app.records("comments").create({"body": "c2", "post": p.id})
    return {"post": p.id, "bare": bare.id, "c1": c1.id, "c2": c2.id, "ann": ann.id, "bob": bob.id, "cy": cy.id}  # fmt: skip


def get(client, path, expand, headers=None, **params):
    r = client.get(path, params={"expand": expand, **params}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def test_paths_that_start_the_same_way_are_merged():
    assert expand._tree([" a.b ", "a", "a.b.", "c", "", "c", ".", "a.d"]) == {"a": {"b": {}, "d": {}}, "c": {}}
    assert expand._tree(["a.b.c.d.e.f.g.h"]) == {"a": {"b": {"c": {"d": {"e": {"f": {}}}}}}}  # at most 6 levels


def test_a_path_that_fails_leaves_the_others(client, data):
    path = f"/api/collections/posts/records/{data['post']}"
    post = get(client, path, "comments_via_post.nope,comments_via_post.post.author,comments_via_post.post.nope,author.nope,nope")
    assert list(post["expand"]) == ["comments_via_post"]  # author has nothing that works
    assert [c["expand"]["post"]["expand"]["author"]["name"] for c in post["expand"]["comments_via_post"]] == ["ann", "ann"]


@pytest.mark.parametrize("kind", ["plain", "index", "partial index", "multiple"])
def test_back_relations_of_a_whole_page(client, su, app, data, monkeypatch, kind):
    monkeypatch.setattr(expand, "MAX_BACK", 3)
    index = {"index": ["CREATE INDEX `idx_n` ON `notes` (`post`)"], "partial index": ["CREATE INDEX `idx_n` ON `notes` (`post`) WHERE `post` = 'x'"]}
    r = client.post("/api/collections", headers=su, json={"name": "notes", "viewRule": "", "indexes": index.get(kind, []), "fields": [
        {"type": "relation", "name": "post", "collectionId": app.find_collection("posts")["id"], "maxSelect": 2 if kind == "multiple" else 1}]})  # fmt: skip
    assert r.status_code == 200, r.text
    third = app.records("posts").create({"title": "p3"}).id
    want = {data["post"]: [], data["bare"]: [], third: []}
    for i in range(12):
        target = data["post"] if i < 10 else data["bare"]
        targets = [target, third] if kind == "multiple" and i == 11 else target
        note = app.records("notes").create({"post": targets}).id
        for t in targets if isinstance(targets, list) else [targets]:
            want[t].append(note)
    items = get(client, "/api/collections/posts/records", "notes_via_post")["items"]
    got = {i["id"]: [n["id"] for n in i["expand"].get("notes_via_post", [])] for i in items}
    assert got == {k: v[:3] for k, v in want.items()}


def test_shared_paths_are_loaded_once(client, app, data):
    seen = []

    @app.on_record_enrich("comments")
    def count(e):
        seen.append(e.record.id)
        e.next()

    get(client, "/api/collections/posts/records", "comments_via_post.post.author,comments_via_post.post.coauthors,comments_via_post")
    assert sorted(seen) == sorted([data["c1"], data["c2"]])


def test_single_and_multiple(client, data):
    post = get(client, f"/api/collections/posts/records/{data['post']}", "author,coauthors")
    assert post["expand"]["author"]["name"] == "ann"
    assert post["expand"]["author"]["collectionName"] == "authors"
    assert [a["name"] for a in post["expand"]["coauthors"]] == ["cy", "ann"]  # bob fails the view rule, order kept
    bare = get(client, f"/api/collections/posts/records/{data['bare']}", "author")
    assert bare["expand"] == {}
    assert "expand" not in client.get(f"/api/collections/posts/records/{data['bare']}").json()


def test_view_rule_nil_and_superuser(client, data, su):
    path = f"/api/collections/posts/records/{data['post']}"
    assert "secret" not in get(client, path, "secret").get("expand", {})  # failed paths are dropped, not errors
    full = get(client, path, "secret,coauthors", headers=su)
    assert full["expand"]["secret"]["name"] == "gold"
    assert len(full["expand"]["coauthors"]) == 3


def test_nested_back_relation_and_merge(client, data):
    comments = get(client, "/api/collections/comments/records", "post.author,post.coauthors", sort="body")["items"]
    post = comments[0]["expand"]["post"]
    assert post["expand"]["author"]["name"] == "ann" and len(post["expand"]["coauthors"]) == 2
    post = get(client, f"/api/collections/posts/records/{data['post']}", "comments_via_post.post")
    via = post["expand"]["comments_via_post"]
    assert sorted(c["body"] for c in via) == ["c1", "c2"]  # no unique index on comments.post: a list
    assert via[0]["expand"]["post"]["id"] == data["post"]


def test_expand_with_fields(client, data):
    post = get(client, f"/api/collections/posts/records/{data['post']}", "author", fields="id,expand.author.name")
    assert post == {"id": data["post"], "expand": {"author": {"name": "ann"}}}


def test_a_long_excerpt_is_not_slow():
    import time

    from pybase.tools.picker import excerpt

    start = time.monotonic()
    assert excerpt("<p>x" * 20_000, 1_000_000).startswith("x x")
    assert time.monotonic() - start < 2  # takes about 0.1, and over 3 if the length is recounted


def test_realtime_expand(app, data):
    sent = []
    c = Client()
    c.send = lambda name, payload: sent.append(json.loads(payload))
    c.subscribe("comments/*?options=" + quote(json.dumps({"query": {"expand": "post"}})))
    app.subscriptions.register(c)
    app.records("comments").create({"body": "c3", "post": data["post"]})
    assert sent[0]["record"]["expand"]["post"]["title"] == "p1"


def test_hidden_relation_is_not_expanded_for_non_superusers(client, su, app, data, user_auth):
    # expanding a hidden relation would show that two records are linked, even when both are readable
    authors = app.find_collection("authors")["id"]
    posts = app.find_collection("posts")["id"]
    r = client.post("/api/collections", headers=su, json={"name": "links", "listRule": "", "viewRule": "", "fields": [
        {"type": "relation", "name": "author", "collectionId": authors, "hidden": True},
        {"type": "relation", "name": "post", "collectionId": posts, "hidden": True}]})  # fmt: skip
    assert r.status_code == 200, r.text
    link = app.records("links").create({"author": data["ann"], "post": data["post"]})
    for headers in ({}, user_auth):
        assert get(client, f"/api/collections/links/records/{link.id}", "author", headers).get("expand", {}) == {}
        post = get(client, f"/api/collections/posts/records/{data['post']}", "links_via_post", headers)
        assert "links_via_post" not in post.get("expand", {})  # a hidden back-relation counts too
    assert get(client, f"/api/collections/links/records/{link.id}", "author", su)["expand"]["author"]["name"] == "ann"
    post = get(client, f"/api/collections/posts/records/{data['post']}", "links_via_post", su)
    assert post["expand"]["links_via_post"][0]["id"] == link.id
