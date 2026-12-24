"""Attacks on reading: every way to read a record, for every kind of visitor and rule."""

import pytest

URL = "/api/collections"
RULES = {"closed": None, "owned": "owner = @request.auth.id", "public": ""}
READERS = {"closed": {"superuser"}, "owned": {"superuser", "owner"}, "public": {"guest", "owner", "other", "staff", "superuser"}}


def save(client, su, name, **body):
    r = client.post(URL, headers=su, json={"name": name, **body})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def total(client, collection, **params):
    r = client.get(f"{URL}/{collection}/records", params=params)
    assert r.status_code == 200, r.text  # a refused filter proves nothing
    return r.json()["totalItems"]


def batch(client, headers, method, url, body):
    return client.post("/api/batch", headers=headers, json={"requests": [{"method": method, "url": url, "body": body}]})


# Every way to read the record `r` that `rig` describes, and the one rule that guards it. The others are open to everyone.
# Each returns a response with the record's text, if it can be read. A new way is one more line.
WAYS = {
    "list": ("listRule", lambda c, h, r: c.get(f"{URL}/{r['in']}/records", headers=h)),
    "list by id": ("listRule", lambda c, h, r: c.get(f"{URL}/{r['in']}/records", headers=h, params={"filter": f"id = '{r['id']}'"})),
    "view": ("viewRule", lambda c, h, r: c.get(f"{URL}/{r['in']}/records/{r['id']}", headers=h)),
    "expand": ("viewRule", lambda c, h, r: c.get(f"{URL}/{r['doors']}/records/{r['door']}?expand=to", headers=h)),
    "expand back": ("viewRule", lambda c, h, r: c.get(f"{URL}/{r['doors']}/records/{r['door']}?expand={r['in']}_via_door", headers=h)),
    "expand nested": ("viewRule", lambda c, h, r: c.get(f"{URL}/{r['gates']}/records?expand=door.to,door.{r['in']}_via_door", headers=h)),
    "expand in a batch": ("viewRule", lambda c, h, r: batch(c, h, "PATCH", f"{URL}/{r['doors']}/records/{r['door']}?expand=to", {})),
    "view collection, list": ("copy", lambda c, h, r: c.get(f"{URL}/{r['copies']}/records", headers=h)),
    "view collection, view": ("copy", lambda c, h, r: c.get(f"{URL}/{r['copies']}/records/{r['id']}", headers=h)),
    "file": ("viewRule", lambda c, h, r: c.get(
        f"/api/files/{r['in']}/{r['id']}/{r['file']}", params={"token": c.post("/api/files/token", headers=h).json().get("token", "")}
    )),
    "batch": ("updateRule", lambda c, h, r: batch(c, h, "PATCH", f"{URL}/{r['in']}/records/{r['id']}", {})),
    "batch upsert": ("updateRule", lambda c, h, r: batch(c, h, "PUT", f"{URL}/{r['in']}/records", {"id": r["id"]})),
}  # fmt: skip


@pytest.fixture
def rig(app, client, visitors, targets):
    """Makes a target reachable in every way: from public `doors` and `gates`, in a file and through a view."""
    su = visitors["superuser"]
    app.save_settings({"batch": {"enabled": True}})

    def make(name, guarded):
        target, col = targets[name], app.find_collection(name)
        text = f"text-of-{name}"
        door_fields = [{"type": "relation", "name": "to", "collectionId": col["id"]}]
        names = {key: f"{key}_{name}" for key in ("doors", "gates", "copies")}
        doors = save(client, su, names["doors"], fields=door_fields, listRule="", viewRule="", updateRule="")
        fields = [*col["fields"], {"type": "relation", "name": "door", "collectionId": doors}, {"type": "file", "name": "doc", "protected": True}]
        rules = {key: RULES[name] if key == guarded else "" for key in ("listRule", "viewRule", "updateRule")}
        assert client.patch(f"{URL}/{name}", headers=su, json={"fields": fields, **rules}).status_code == 200
        door = app.records(names["doors"]).create({"to": target.id})
        gates = [{"type": "relation", "name": "door", "collectionId": doors}]
        save(client, su, names["gates"], fields=gates, listRule="", viewRule="")
        app.records(names["gates"]).create({"door": door.id})
        r = client.patch(f"{URL}/{name}/records/{target.id}", headers=su, data={"title": text, "door": door.id}, files={"doc": ("a.txt", text)})
        assert r.status_code == 200, r.text
        query = f"select id, title, owner, secret from {name}"
        save(client, su, names["copies"], type="view", viewQuery=query, listRule=RULES[name], viewRule=RULES[name])
        return names | {"in": name, "id": target.id, "door": door.id, "file": r.json()["doc"], "text": text, "secret": target.get("secret")}

    return make


@pytest.mark.parametrize("way", WAYS)
def test_only_readers_can_read(client, visitors, rig, way):
    guarded, read = WAYS[way]
    for name in RULES:
        r = rig(name, guarded)
        answers = {visitor: read(client, headers, r).text for visitor, headers in visitors.items()}
        assert {visitor for visitor, text in answers.items() if r["text"] in text} == READERS[name], name
        assert {visitor for visitor, text in answers.items() if r["secret"] in text} <= {"superuser"}, name


# --- hidden fields and emails ----------------------------------------------------------------


HIDDEN_SEARCHES = [
    *({"filter": f"{field} {op} '%'"} for field in ("secret", "secret:lower", "next.secret", "public_via_next.secret") for op in ("~", "?~", "!~", ">")),
    {"filter": "secret:each ?~ '%'"},
    {"filter": "secret:length > 0"},
    {"filter": "secret:isset = true"},
    {"filter": "title = secret"},
    {"filter": "strftime('%Y', secret) != ''"},
    {"filter": "geoDistance(secret, 0, 0, 0) >= 0"},
    {"filter": "title != '' || secret ~ 'a'"},
    {"filter": "owner.password ~ '$2'"},
    {"filter": "owner.tokenKey ~ '%'"},
    {"sort": "secret"},
    {"sort": "-secret:lower"},
    {"sort": "title,owner.tokenKey"},
    {"sort": "next.secret"},
]  # fmt: skip


def test_hidden_fields_cannot_be_searched(client, visitors, targets):
    everyone = {"listRule": "", "viewRule": ""}
    for name in ("owned", "users"):  # otherwise their list rule would refuse first
        assert client.patch(f"{URL}/{name}", headers=visitors["superuser"], json=everyone).status_code == 200
    for visitor in ("guest", "owner", "other", "staff"):
        for params in HIDDEN_SEARCHES:
            assert client.get(f"{URL}/public/records", params=params, headers=visitors[visitor]).status_code == 400, (visitor, params)


def test_the_hash_of_a_password_field_cannot_be_guessed(client, app, visitors):
    su = visitors["superuser"]
    door = save(client, su, "doors", listRule="", fields=[{"type": "password", "name": "pin"}])
    save(client, su, "keys", listRule="", fields=[{"type": "relation", "name": "door", "maxSelect": 1, "collectionId": door}])
    app.records("keys").create({"door": app.records("doors").create({"pin": "12345678"}).id})
    for name, path in (("doors", "pin"), ("keys", "door.pin")):
        address = f"/api/collections/{name}/records"
        for params in ({"filter": f'{path} ~ "$2%"'}, {"filter": f'{path}:lower > "$2"'}, {"sort": path}):
            assert client.get(address, params=params).status_code == 400, params
            assert client.get(address, params=params, headers=su).status_code == 200, params


def test_fields_cannot_bring_back_what_is_hidden(client, app, visitors, targets):
    assert client.patch(f"{URL}/users", headers=visitors["superuser"], json={"viewRule": ""}).status_code == 200
    secrets = [t.get("secret") for t in targets.values()]
    owner = app.records("users").get("user00000000001")
    secrets += [owner.get("email"), owner.get("tokenKey"), owner.get("password:hash")]
    for fields in ("secret", "*", "*,secret", "items.secret", "expand.next.secret", "expand.*", "secret:excerpt(99)", "expand.owner.email"):
        for url in (f"{URL}/public/records", f"{URL}/public/records/{targets['public'].id}"):
            r = client.get(url, params={"expand": "next,owner", "fields": fields})
            assert r.status_code == 200 and not [s for s in secrets if s in r.text], fields


@pytest.fixture
def accounts(app, client, su):
    """Everyone can list users. A team has a member with a visible email, and `bob`, whose email is hidden."""
    assert client.patch(f"{URL}/users", headers=su, json={"listRule": "", "viewRule": ""}).status_code == 200
    ids = {}
    for name, visible in (("ann", True), ("bob", False), ("cy", True)):
        data = {"email": f"{name}@example.com", "password": "x" * 10, "emailVisibility": visible}
        ids[name] = app.records("users").create(data).id
    members = {"type": "relation", "name": "members", "collectionId": app.find_collection("users")["id"], "maxSelect": 9}
    save(client, su, "teams", listRule="", viewRule="", fields=[members])
    app.records("teams").create({"members": [ids["ann"], ids["bob"]]})
    return ids


def differs(client, collection, template):
    """Whether a guess about bob's email changes the answer when it's right."""
    right, wrong = (total(client, collection, filter=template.replace("GUESS", guess)) for guess in ("bob", "bib"))
    return right != wrong


@pytest.mark.parametrize(("collection", "template"), [
    ("users", "email ~ 'GUESS%'"),
    ("users", "email:lower = 'GUESS@example.com'"),
    ("users", "email !~ 'GUESS%'"),
    ("users", "id != '' && (email ~ 'GUESS%' || email ~ 'x')"),
    ("users", "email = 'GUESS@example.com' || email != 'GUESS@example.com' && email ~ 'x'"),
    ("users", "strftime('%Y', email) = 'GUESS' || email:lower > 'GUESS'"),
    ("teams", "members.email ?~ 'GUESS%'"),
    ("teams", "members.email !~ 'GUESS%'"),
    ("teams", "members.email != 'GUESS@example.com'"),
])  # fmt: skip
def test_hidden_emails_cannot_be_guessed(client, accounts, collection, template):
    assert not differs(client, collection, template)


@pytest.mark.parametrize("sort", ["email", "-email:lower", "owner.email"])
def test_sorting_does_not_show_where_a_hidden_email_belongs(client, app, su, accounts, sort):
    collection = "users"
    if "." in sort:
        collection = "things"
        owner = {"type": "relation", "name": "owner", "collectionId": app.find_collection("users")["id"]}
        save(client, su, collection, listRule="", fields=[owner])
        for id in accounts.values():
            app.records(collection).create({"owner": id})

    def order(**headers):
        items = client.get(f"{URL}/{collection}/records", params={"sort": sort}, **headers).json()["items"]
        return [i.get("owner", i["id"]) for i in items]

    before, seen_by_superuser = order(), order(headers=su)
    app.records("users").update(accounts["bob"], {"email": "zoe@example.com"})
    assert order() == before
    assert order(headers=su) != seen_by_superuser


def test_a_hidden_email_counts_as_empty(client, su, accounts):
    def found(headers=None):
        items = client.get(f"{URL}/users/records", params={"filter": "email = ''"}, headers=headers).json()["items"]
        return {i["id"] for i in items}

    assert accounts["bob"] in found() and accounts["ann"] not in found()
    assert not found(su)


# --- records behind a rule -------------------------------------------------------------------


@pytest.fixture
def posts(app, client, su):
    """`mixed` has an open and a closed comment, `quiet` only a closed one, `empty` none. Everyone can see the posts."""
    post = save(client, su, "posts", listRule="", viewRule="", fields=[{"type": "text", "name": "title"}])
    fields = [{"type": "relation", "name": "post", "collectionId": post}, {"type": "text", "name": "text"}, {"type": "bool", "name": "open"}]
    save(client, su, "comments", listRule="open = true", viewRule="open = true", fields=fields)
    ids = {name: app.records("posts").create({"title": name}).id for name in ("mixed", "quiet", "empty")}
    for name, text, is_open in (("mixed", "hello", True), ("mixed", "bob", False), ("quiet", "bob", False)):
        app.records("comments").create({"post": ids[name], "text": text, "open": is_open})
    return ids


@pytest.mark.parametrize("template", [
    "comments_via_post.text ?~ 'GUESS%'",
    "comments_via_post.text ?!~ 'GUESS%'",
    "comments_via_post.text !~ 'GUESS%'",
    "comments_via_post.text != 'GUESS'",
])  # fmt: skip
def test_closed_records_cannot_be_guessed(client, posts, template):
    assert not differs(client, "posts", template)


def test_a_filter_does_not_show_which_records_have_closed_ones(client, posts):
    found = {name: total(client, "posts", filter=f"title = '{name}' && (comments_via_post.id = '' || title != '')") for name in ("quiet", "empty")}
    assert found["quiet"] == found["empty"]


@pytest.mark.parametrize("path", ["next.title", "next.next.title"])
def test_relations_follow_the_list_rule(client, app, visitors, targets, path):
    if path == "next.next.title":
        for visitor, headers in visitors.items():
            r = client.get(f"{URL}/public/records", params={"filter": f"{path} ~ '%'"}, headers=headers)
            assert r.status_code == (200 if visitor == "superuser" else 400), visitor
        # now everyone may see the last record, but not the owned one that leads to it
        assert client.patch(f"{URL}/closed", headers=visitors["superuser"], json={"listRule": ""}).status_code == 200
    # `lonely` has no relation. To those who can't see where it leads, the target looks the same
    app.records("public").create({"id": "lonely000000000", "title": "lonely"})
    target = targets["public"].id
    for visitor, headers in visitors.items():

        def found(headers=headers, **params):
            return {i["id"] for i in client.get(f"{URL}/public/records", params=params, headers=headers).json()["items"]}

        sees = visitor in READERS["owned"]
        assert found(filter=f"{path} ~ '%'") == ({target} if sees else set()), visitor
        assert found(filter=f"{path} = ''") == ({"lonely000000000"} if sees else {target, "lonely000000000"}), visitor
        assert found(sort=path) == {target, "lonely000000000"}, visitor


def test_a_list_rule_still_sees_closed_records(client, app, su, posts):
    # the rule and the filter use the same relation, but only the rule may see the closed comment
    rule = "comments_via_post.text ?= 'bob'"
    assert client.patch(f"{URL}/posts", headers=su, json={"listRule": rule}).status_code == 200
    assert total(client, "posts") == 2
    assert total(client, "posts", filter="comments_via_post.text = 'hello'") == 1
    assert total(client, "posts", filter=rule) == 0


def test_a_list_rule_with_relations_hides_records_from_filters(client, su, posts):
    rule = "post.title = 'quiet' && post.comments_via_post.open = false"
    assert client.patch(f"{URL}/comments", headers=su, json={"listRule": rule}).status_code == 200
    for op in ("=", "?="):
        assert total(client, "posts", filter=f"comments_via_post.text {op} 'bob'") == 1
    assert total(client, "posts", filter="comments_via_post.text = ''") == 2


def test_a_closed_record_looks_like_a_missing_one(client, visitors, targets, rig):
    rig("owned", "viewRule")
    name = client.get(f"{URL}/owned/records", headers=visitors["owner"]).json()["items"][0]["doc"]
    client.patch(f"{URL}/owned", headers=visitors["superuser"], json={"listRule": RULES["owned"], "updateRule": RULES["owned"], "deleteRule": RULES["owned"]})

    def answers(id, headers):
        url = f"{URL}/owned/records/{id}"
        sent = [
            client.get(url, headers=headers), client.get(url + "?expand=next&fields=id", headers=headers),
            client.get(f"{URL}/owned/records", params={"filter": f"id = '{id}'"}, headers=headers),
            client.get(f"/api/files/owned/{id}/{name}", headers=headers), client.get(f"/api/files/owned/{id}/{name}?thumb=100x100", headers=headers),
            client.patch(url, json={"title": "x"}, headers=headers), client.delete(url, headers=headers),
            batch(client, headers, "PATCH", url, {"title": "x"}), batch(client, headers, "DELETE", url, {}),
        ]  # fmt: skip
        return [(r.status_code, r.text) for r in sent]

    for visitor in ("guest", "other", "staff"):
        assert answers(targets["owned"].id, visitors[visitor]) == answers("missing00000000", visitors[visitor]), visitor


@pytest.mark.parametrize("body", ["{", "[]", "{}", '{"title": 1, "next+": "x", "id": "y"}'])
def test_a_broken_body_does_not_show_which_records_exist(client, targets, body):
    url, headers = f"{URL}/owned/records/", {"Content-Type": "application/json"}
    closed, missing = (client.patch(url + id, content=body, headers=headers) for id in (targets["owned"].id, "missing00000000"))
    assert (closed.status_code, closed.text) == (missing.status_code, missing.text)


def test_a_repeated_query_parameter_counts_once(client, app, su, targets, visitors):
    """The first value counts, for the rules as well as for what the request does."""
    rule = "@request.query.key = 'right' && @request.query.filter:isset = false"
    assert client.patch(f"{URL}/public", headers=su, json={"viewRule": rule, "listRule": "@request.query.filter !~ 'secret'"}).status_code == 200
    one, many = f"{URL}/public/records/{targets['public'].id}", f"{URL}/public/records"
    assert client.get(f"{one}?key=right&key=wrong").status_code == 200
    assert client.get(f"{one}?key=wrong&key=right").status_code == 404
    assert client.get(f"{one}?key=&key=right").status_code == 404  # an empty value counts too

    ask = f"{many}?filter=title='public'&filter="
    assert client.get(ask + "secret='x'").json()["totalItems"] == 1  # the rule and the filter use the first one
    assert client.get(f"{many}?filter=secret='x'&filter=title='public'").status_code == 400
    assert client.get(f"{many}?filter=@collection.closed.id!=''&filter=").status_code == 403
    assert client.get(ask + "@collection.closed.id!=''").status_code == 200
    shown = client.get(f"{many}?perPage=1&perPage=7&fields=id&fields=*", headers=su).json()
    assert shown["perPage"] == 1 and shown["items"] == [{"id": targets["public"].id}]


def test_a_repeated_header_counts_once(client, app, su, targets):
    """The first value counts, in a batch too. There the address still comes from the last one, which the proxy wrote."""
    rule = "@request.headers.x_key = 'right'"
    assert client.patch(f"{URL}/public", headers=su, json={"viewRule": rule, "updateRule": rule}).status_code == 200
    app.save_settings({"batch": {"enabled": True}, "trustedProxy": {"headers": ["X-Real-IP"]}})
    seen = []

    @app.on_record_update_request("public")
    def note(e):
        seen.append(e.request_event.ip)
        e.next()

    url = f"{URL}/public/records/{targets['public'].id}"
    addresses = [("X-Real-IP", "203.0.113.1"), ("X-Real-IP", "203.0.113.2")]
    for keys, works in ((["right", "wrong"], True), (["wrong", "right"], False), (["", "right"], False)):
        headers = [*(("X-Key", k) for k in keys), *addresses]
        assert client.get(url, headers=headers).status_code == (200 if works else 404)
        assert batch(client, headers, "PATCH", url, {"title": "x"}).status_code == (200 if works else 400)
    assert seen == ["203.0.113.2"]


def test_a_batch_item_cannot_replace_a_real_header(client, app, su, targets):
    """A rule may check a header that a proxy sets, so the client can't change it for one item. It can add others."""
    assert client.patch(f"{URL}/public", headers=su, json={"updateRule": "@request.headers.x_key = 'right'"}).status_code == 200
    app.save_settings({"batch": {"enabled": True}})
    for name in ("X-Key", "x-key", "X_Key"):
        item = {"method": "PATCH", "url": f"{URL}/public/records/{targets['public'].id}", "body": {}, "headers": {name: "right"}}
        assert client.post("/api/batch", headers={"X-Key": "wrong"}, json={"requests": [item]}).status_code == 400, name
        assert client.post("/api/batch", json={"requests": [item]}).status_code == 200, name


def test_a_repeated_file_token_counts_once(client, app, su, visitors, targets):
    r = client.post(URL, headers=su, json={"name": "papers", "viewRule": "@request.auth.id != ''", "fields": [
        {"type": "file", "name": "doc", "protected": True}]})  # fmt: skip
    assert r.status_code == 200, r.text
    rec = client.post(f"{URL}/papers/records", headers=su, files={"doc": ("a.txt", b"hello")}).json()
    token = client.post("/api/files/token", headers=visitors["owner"]).json()["token"]
    url = f"/api/files/papers/{rec['id']}/{rec['doc']}"
    assert client.get(f"{url}?token={token}&token=x").status_code == 200
    assert client.get(f"{url}?token=x&token={token}").status_code == 404


@pytest.mark.parametrize("hidden", [False, True])
def test_expand_does_not_show_that_something_is_there(client, app, su, posts, hidden):
    # a closed collection, or an open one with a hidden relation
    rule = "" if hidden else None
    post = app.find_collection("posts")["id"]
    save(client, su, "notes", viewRule=rule, fields=[{"type": "relation", "name": "post", "collectionId": post, "hidden": hidden}])
    app.records("notes").create({"post": posts["mixed"]})
    linked, bare = (client.get(f"{URL}/posts/records/{posts[name]}?expand=notes_via_post").json() for name in ("mixed", "empty"))
    assert linked["expand"] == bare["expand"] == {}
    # one level down: the open comment of `mixed` leads to a post with notes, a new one to a post without
    app.records("comments").create({"post": posts["empty"], "text": "hello", "open": True})
    items = client.get(f"{URL}/comments/records?expand=post.notes_via_post").json()["items"]
    assert [i["expand"]["post"]["expand"] for i in items] == [{}, {}]


# --- forbidden words -------------------------------------------------------------------------


FORBIDDEN = [
    "@collection.closed.title ~ '%'", "@collection.closed:x.title ?~ '%'", "@request.auth.id = ''", "@request.query.filter != ''",
    "@Collection.closed.title ~ '%'", "@COLLECTION.closed.title ~ '%'", "@collection .closed.title ~ '%'", "@collection\n.closed.title ~ '%'",
    "@collection//\n.closed.title ~ '%'", "@collection. closed.title ~ '%'", "@Request.auth.id = ''", "@request .auth.id = ''", "@request//x\n.auth.id = ''",
    "title != '' || @request.auth.id = ''", "(@collection.closed.title ~ '%')", "strftime('%Y', @collection.closed.title) = ''", "@request = ''",
]  # fmt: skip


def test_forbidden_words(client, visitors, targets):
    for text in FORBIDDEN:
        name = text.split(" ~")[0].split(" =")[0]
        for visitor in ("guest", "owner", "staff"):
            for params in ({"filter": text}, {"sort": name}, {"sort": "-title," + name}):
                r = client.get(f"{URL}/public/records", params=params, headers=visitors[visitor])
                assert r.status_code in (400, 403), (params, r.text)


# --- hooks -----------------------------------------------------------------------------------


@pytest.mark.parametrize("visitor", ["guest", "owner", "superuser"])
def test_what_a_request_hook_hides_stays_hidden(client, app, visitors, targets, visitor):
    @app.on_record_view_request("public")
    def hide(e):
        e.record.hide("title")
        e.next()

    assert "title" not in client.get(f"{URL}/public/records/{targets['public'].id}", headers=visitors[visitor]).json()


@pytest.mark.parametrize("visitor", ["guest", "owner", "superuser"])
@pytest.mark.parametrize("before", [True, False])
def test_what_a_hook_hides_stays_hidden(client, app, visitors, targets, visitor, before):
    @app.on_record_enrich("public")
    def hide(e):
        if before:
            e.record.hide("title")
        e.next()
        if not before:
            e.record.hide("title")

    save(client, visitors["superuser"], "doors", listRule="", fields=[{"type": "relation", "name": "to", "collectionId": targets["public"].collection["id"]}])
    app.records("doors").create({"to": targets["public"].id})
    headers = visitors[visitor]
    listed = client.get(f"{URL}/public/records", headers=headers).json()["items"][0]
    viewed = client.get(f"{URL}/public/records/{targets['public'].id}", headers=headers).json()
    expanded = client.get(f"{URL}/doors/records?expand=to", headers=headers).json()["items"][0]["expand"]["to"]
    assert ["title" in r for r in (listed, viewed, expanded)] == [False] * 3
    assert ["secret" in r for r in (listed, viewed, expanded)] == [visitor == "superuser"] * 3


HALF = "owner = (title != '')"  # looks as if it checked the owner


def test_a_half_comparison_is_refused(client, su, targets):
    for body in ({"listRule": HALF}, {"viewRule": "title != '' (owner = @request.auth.id)"}):
        r = client.patch(f"{URL}/owned", headers=su, json=body)
        assert r.status_code == 400 and "before the bracket" in r.text
    assert client.get(f"{URL}/public/records", params={"filter": HALF}).status_code == 400


def test_a_stored_half_comparison_lets_nobody_in(app, client, su, targets, caplog):
    """Versions before 0.3.1 accepted these rules, and read them without their first half."""
    doc = targets["owned"].id
    file = {"type": "file", "name": "doc", "protected": True}
    fields = client.get(f"{URL}/owned", headers=su).json()["fields"]
    assert client.patch(f"{URL}/owned", headers=su, json={"fields": [*fields, file]}).status_code == 200
    r = client.patch(f"{URL}/owned/records/{doc}", headers=su, files={"doc": ("a.txt", b"hello")})
    name = r.json()["doc"]
    app.records("users").create({"email": "half@example.com", "password": "password123", "verified": True})
    login = {"identity": "half@example.com", "password": "password123"}
    signed_in = client.post(f"{URL}/users/auth-with-password", json=login)
    assert signed_in.status_code == 200
    user = {"Authorization": signed_in.json()["token"]}
    with app.db.write() as tx:
        rules = ", ".join(f"`{k}` = ?" for k in ("listRule", "viewRule", "createRule", "updateRule", "deleteRule"))
        tx.execute(f"UPDATE `_collections` SET {rules} WHERE `name` = 'owned'", [HALF] * 5)
        half = "id = (id != '')"
        tx.execute("UPDATE `_collections` SET `options` = json_set(`options`, '$.authRule', ?, '$.manageRule', ?) WHERE `name` = 'users'", (half, half))

    app.close()
    app.bootstrap()  # the server still starts
    for rule in ("listRule", "viewRule", "createRule", "updateRule", "deleteRule"):
        assert f"the {rule} of the collection 'owned' can't be read" in caplog.text
    assert "the authRule of the collection 'users'" in caplog.text and "the manageRule of the collection 'users'" in caplog.text
    assert caplog.text.count("can't be read") == 7

    url = f"{URL}/owned/records"
    token = client.post("/api/files/token", headers=user).json()["token"]
    for headers in ({}, user):
        assert client.get(url, headers=headers).status_code == 400
        assert client.get(f"{url}/{doc}", headers=headers).status_code == 404
        assert client.post(url, headers=headers, json={"title": "x"}).status_code == 400
        assert client.patch(f"{url}/{doc}", headers=headers, json={"title": "x"}).status_code == 404
        assert client.delete(f"{url}/{doc}", headers=headers).status_code == 404
        shown = client.get(f"{URL}/public/records?expand=next", headers=headers).json()["items"][0]
        assert shown["expand"] == {}  # the same as for a record with nothing behind it
        assert client.get(f"{URL}/public/records", headers=headers, params={"filter": "next.title != ''"}).status_code == 400
    assert client.get(f"/api/files/owned/{doc}/{name}", params={"token": token}).status_code == 404
    assert client.post(f"{URL}/users/auth-with-password", json=login).status_code >= 400
    assert client.get(url, headers=su).status_code == 200
