"""The demos start with their sample data, and their rules and hooks hold. The desktop window itself isn't tested: it needs Qt."""

import json
import runpy
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from pybase.apis import new_asgi
from pybase.core import migrations

DEMOS = Path(__file__).parent.parent / "demos"


@pytest.fixture
def demo(request, tmp_path):
    app = runpy.run_path(str(DEMOS / request.param / "main.py"))["app"]
    app.data_dir = tmp_path
    app.bootstrap()
    migrations.up(app)
    app.save_settings({"rateLimits": {"enabled": False}})
    with TestClient(new_asgi(app, app.router)) as client:
        yield client
    app.close()


def login(client, email, collection="users"):
    answer = client.post(f"/api/collections/{collection}/auth-with-password", json={"identity": email, "password": "pybase123"})
    assert answer.status_code == 200
    return {"Authorization": answer.json()["token"]}


@pytest.mark.parametrize("demo", ["game", "blog", "todo"], indirect=True)
def test_the_admin_can_log_in(demo):
    assert demo.get("/api/collections", headers=login(demo, "admin@demo", "_superusers")).status_code == 200


@pytest.mark.parametrize("demo", ["game"], indirect=True)
def test_game_sets_the_time_itself_and_refuses_made_up_runs(demo):
    url = "/api/collections/runs/records"
    run = json.loads((DEMOS / "game" / "sample_runs.json").read_text(encoding="utf-8"))[0]
    saved = demo.post(url, json=run | {"time": 1})
    assert saved.status_code == 200 and saved.json()["time"] == round(run["ticks"] / 60 + 2 * run["missed"], 2)
    for wrong in ({"ticks": 60}, {"path": run["path"][:20], "ticks": 54}, {"path": [0, 0, 0, 9000], "ticks": 6}, {"path": "x"}, {"path": [None] * len(run["path"])}):
        assert demo.post(url, json=run | wrong).status_code == 400, wrong
    assert demo.get("/").status_code == demo.get("/sim.js").status_code == 200
    assert demo.get("/main.py").status_code == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_game_and_server_agree_on_the_course():
    sim = (DEMOS / "game" / "web" / "sim.js").as_uri()
    code = f"import('{sim}').then((m) => console.log(m.FINISH, m.EVERY))"
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=30).stdout
    main = runpy.run_path(str(DEMOS / "game" / "main.py"))
    assert out.split() == [str(main["FINISH"]), str(main["EVERY"])]


@pytest.mark.parametrize("demo", ["blog"], indirect=True)
def test_blog_hides_what_is_not_published_and_escapes_the_rest(demo):
    admin, posts = login(demo, "admin@demo", "_superusers"), "/api/collections/posts/records"
    everything = {p["slug"]: p for p in demo.get(posts, headers=admin).json()["items"]}
    public = {p["slug"] for p in demo.get(posts).json()["items"]}
    hidden = set(everything) - public
    assert len(public) == 5 and len(hidden) == 2  # one is a draft, one is scheduled
    pages = demo.get("/").text + demo.get("/feed.xml").text
    for slug in public:
        assert slug in pages and demo.get(f"/posts/{slug}").status_code == 200
    for slug in hidden:
        assert slug not in pages and demo.get(f"/posts/{slug}").status_code == 404
        comment = {"post": everything[slug]["id"], "name": "Ann", "text": "Hi"}
        assert demo.post("/api/collections/comments/records", json=comment).status_code == 400

    new = {"title": "<b>Ann's</b> kale", "body": "<script>", "published": "2026-01-01 00:00:00.000Z"}
    assert demo.post(posts, json=new, headers=admin).json()["slug"] == "b-anns-b-kale"
    page = demo.get("/posts/b-anns-b-kale").text
    assert "<b>" not in page and "<p>&lt;script&gt;</p>" in page


@pytest.mark.parametrize("demo", ["blog"], indirect=True)
def test_blog_takes_comments_without_links(demo):
    post = demo.get("/api/collections/posts/records").json()["items"][0]["id"]
    comment = {"post": post, "name": "Ann", "text": "Lovely leeks"}
    assert demo.post("/api/collections/comments/records", json=comment).status_code == 200
    assert demo.post("/api/collections/comments/records", json=comment | {"text": "HTTPS://spam.example"}).status_code == 400


@pytest.mark.parametrize("demo", ["todo"], indirect=True)
def test_todo_lists_are_only_for_their_members(demo):
    ann, chloe, items = login(demo, "ann@demo"), login(demo, "chloe@demo"), "/api/collections/items/records"
    lists = {r["name"]: r["id"] for r in demo.get("/api/collections/lists/records", headers=ann).json()["items"]}
    party = lists["Chloe’s birthday"]
    seen = demo.get("/api/collections/lists/records", headers=chloe).json()["items"]
    assert len(lists) == 3 and {r["name"] for r in seen} == {"Groceries", "Flat"}
    assert demo.get(items).json()["items"] == []
    assert party not in {r["list"] for r in demo.get(items, headers=chloe).json()["items"]}
    assert demo.post(items, json={"list": party, "text": "Spy"}, headers=chloe).status_code == 400

    # who ticked it off comes from the login, not from what was sent
    chloes_id = seen[0]["members"][2]
    mine = demo.post(items, json={"list": lists["Flat"], "text": "Dust", "done_by": chloes_id}, headers=ann).json()
    assert mine["done_by"] == ""
    ticked = demo.patch(f"{items}/{mine['id']}", json={"done": True, "done_by": chloes_id}, headers=ann).json()
    assert ticked["done_by"] not in ("", chloes_id)
    assert demo.patch(f"{items}/{mine['id']}", json={"list": party}, headers=ann).status_code == 404
