<p align="center">
  <a href="https://github.com/1sun12/PyBase"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/hero.png" width="100%" alt="PyBase, a backend you extend in Python. The name stands on the PyBase dashboard, which shows a table of borrowed tools."></a>
</p>

<p align="center">
  <a href="https://github.com/1sun12/PyBase/actions/workflows/ci.yml"><img src="https://github.com/1sun12/PyBase/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-12161c" alt="Python 3.12 or newer">
  <a href="https://github.com/1sun12/PyBase/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-12161c" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/status-pre--alpha-ffd43b" alt="Status: pre-alpha">
</p>

# PyBase

Run `pybase serve` and your app has a database, a REST API, user accounts, file uploads, live updates and a dashboard. When you need logic of your own, you write it in a `main.py` next to your data.

Everything is stored in SQLite, in one folder. PyBase implements an existing, widely used backend API (see [Credits](https://github.com/1sun12/PyBase#credits)), so clients written for that API, including its official JavaScript SDK, work against PyBase unchanged.

> PyBase is pre-alpha (0.2.7). Expect breaking changes before 1.0. It hasn't had an independent security review, so early use is at your own risk. [What has been tested](https://github.com/1sun12/PyBase/blob/main/docs/Running.md)

## Three apps built with it

Each demo starts with one command and brings its own sample data. [Try them](https://github.com/1sun12/PyBase/blob/main/demos/README.md)

<a href="https://github.com/1sun12/PyBase/blob/main/demos/README.md#fall-line-a-game"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/game.png" width="100%" alt="The three best runs ski with you. Four skiers on a slalom course, next to a list of the best times."></a>

**[Fall Line](https://github.com/1sun12/PyBase/blob/main/demos/README.md#fall-line-a-game)**, a ski game. PyBase keeps the leaderboard and the path of every run, so you race the three best ones. A Python hook refuses runs that nobody can have skied.

<p>
  <a href="https://github.com/1sun12/PyBase/blob/main/demos/README.md#plot-14-a-blog"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/blog.png" width="49%" alt="New comments show up while you read. The front page of a gardening blog, and four comments, the newest one highlighted."></a>
  <a href="https://github.com/1sun12/PyBase/blob/main/demos/README.md#fridge-door-a-to-do-list-for-the-desktop"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/todo.png" width="49%" alt="Ben got the eggs. Ann’s list already knows. The same shopping list in two windows, with the eggs ticked off in both."></a>
</p>

**[Plot 14](https://github.com/1sun12/PyBase/blob/main/demos/README.md#plot-14-a-blog)**, a blog. The dashboard is its editor, and comments appear without reloading.

**[Fridge Door](https://github.com/1sun12/PyBase/blob/main/demos/README.md#fridge-door-a-to-do-list-for-the-desktop)**, a to-do list for the desktop. People log in, share lists and see each other's changes live.

## Install

PyBase is not on PyPI yet. Install it from source:

```sh
pip install git+https://github.com/1sun12/PyBase
```

It needs Python 3.12 or newer.

## Quickstart

Create a superuser, then start the server:

```sh
pybase superuser upsert EMAIL PASSWORD
pybase serve
```

The dashboard is now at `http://127.0.0.1:8090/_/`, and the API at `http://127.0.0.1:8090/api/`. Data is kept in `./pb_data`. Change it with `--dir`, and the address with `--http`.

Create a collection in the dashboard, or with `curl` and `jq`:

```sh
TOKEN=$(curl -s -X POST http://127.0.0.1:8090/api/collections/_superusers/auth-with-password \
  -H "Content-Type: application/json" -d '{"identity":"EMAIL","password":"PASSWORD"}' | jq -r .token)

curl -X POST http://127.0.0.1:8090/api/collections -H "Authorization: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"posts","listRule":"","viewRule":"","fields":[
        {"type":"text","name":"title","required":true},
        {"type":"text","name":"slug"}]}'
```

Anyone can now read `posts`, because its list and view rules are empty (`""`). Only superusers can write to it, because the other rules are missing (`null`). A rule can also be a filter, such as `author = @request.auth.id`.

## Extend it in Python

Put a `main.py` next to your data and restart the server. `pybase serve` loads it and uses the `app` it defines:

```python
from pybase import PyBase

app = PyBase()


@app.on_record_create("posts")
def add_slug(e):
    title = e.record.get("title")
    e.record.set("slug", title.lower().replace(" ", "-"))
    e.next()  # the post is saved in here; raise an error before it to refuse


@app.router.get("/api/stats")
def stats(e):
    return e.json(200, {"posts": len(app.records("posts").all())})
```

Every new post now gets a slug, whether it comes from the API, the dashboard or your own code:

```sh
curl -X POST http://127.0.0.1:8090/api/collections/posts/records -H "Authorization: $TOKEN" \
  -H "Content-Type: application/json" -d '{"title":"Hello from Python"}'
```

```json
{
  "collectionId": "pbc_1125843985",
  "collectionName": "posts",
  "id": "q2v5k9dlydah127",
  "slug": "hello-from-python",
  "title": "Hello from Python"
}
```

There are hooks around records, logins, files and emails, and `app.cron` runs functions on a schedule. [Python](https://github.com/1sun12/PyBase/blob/main/docs/Python.md) lists them all.

## The dashboard

<img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/record.png" width="100%" alt="The form of a record in the dashboard. Two changed fields are marked, and the side shows the JSON that will be sent">

Manage collections, records, access rules, logs, backups, webhooks and settings in the browser. The top of each page shows the main API request behind it, and a form shows what it will send before you save, so you can do the same from your own code. [Dashboard guide](https://github.com/1sun12/PyBase/blob/main/docs/Dashboard.md)

## What's included

| Part | What it does |
|---|---|
| [Collections](https://github.com/1sun12/PyBase/blob/main/docs/Collections.md) | 14 field types with validation. Change them while the server runs. [Views](https://github.com/1sun12/PyBase/blob/main/docs/Views.md) are read-only collections made from an SQL query. |
| [Records](https://github.com/1sun12/PyBase/blob/main/docs/Records.md) | List, view, create, update and delete over REST, with [filters](https://github.com/1sun12/PyBase/blob/main/docs/Filters.md), sorting, pagination and `expand`. A [batch](https://github.com/1sun12/PyBase/blob/main/docs/Batch.md) saves several changes in one transaction. |
| [Access rules](https://github.com/1sun12/PyBase/blob/main/docs/Overview.md#api-rules) | One each for list, view, create, update and delete, in the same language as the filters. |
| [Accounts](https://github.com/1sun12/PyBase/blob/main/docs/Auth.md) | Passwords, one-time codes by email, two-step login, and [OAuth2](https://github.com/1sun12/PyBase/blob/main/docs/OAuth2.md) with Google, GitHub or OpenID Connect. |
| [Email](https://github.com/1sun12/PyBase/blob/main/docs/Email.md) | Verification, password reset, email change and login alerts, over your SMTP server. |
| [Realtime](https://github.com/1sun12/PyBase/blob/main/docs/Realtime.md) | Record changes over Server-Sent Events. The same rules decide who gets them. |
| [Files](https://github.com/1sun12/PyBase/blob/main/docs/Files.md) | Uploads on records, with thumbnails and protected files. |
| [Webhooks](https://github.com/1sun12/PyBase/blob/main/docs/Webhooks.md) | Tell other services about record changes. |
| [Rate limits](https://github.com/1sun12/PyBase/blob/main/docs/Settings.md#rate-limits) | On by default in new installations, per action, path and audience. |
| Operations | [Scheduled backups](https://github.com/1sun12/PyBase/blob/main/docs/Backups.md), [logs](https://github.com/1sun12/PyBase/blob/main/docs/Logs.md) and [migration files](https://github.com/1sun12/PyBase/blob/main/docs/Migrations.md). |

## How it works

A request first passes the login check, CORS and the size limit. Then the API rules decide what the caller may read or change, and a change runs through your Python hooks before it's saved in SQLite. Once it's committed, the realtime broker sends it to the subscribers.

```mermaid
flowchart LR
    client["Client app or JS SDK"] -->|HTTP| router["Router and middleware<br/>auth, CORS, body limit"]
    client <-->|SSE| realtime["Realtime broker"]
    router --> api["Record, auth and<br/>collection APIs"]
    api --> rules["Filters and API rules"]
    api --> hooks["Your Python hooks"]
    hooks --> core["Record pipeline"]
    rules --> db[("SQLite<br/>pb_data/data.db")]
    core --> db
    core -->|after commit| realtime
```

## Before you choose it

- PyBase is one process on one server. SQLite has one writer, and realtime connections live in memory, so you can't add workers.
- Files are stored on the server's disk. S3 isn't supported yet.
- It has no HTTPS of its own. Put a proxy such as Caddy or nginx in front of it.

[Running PyBase](https://github.com/1sun12/PyBase/blob/main/docs/Running.md) has the proxy setup, all known limits and a checklist for going online.

## Documentation

Start with [Getting started](https://github.com/1sun12/PyBase/blob/main/docs/GettingStarted.md), which builds a small app in about ten minutes. The [documentation](https://github.com/1sun12/PyBase/blob/main/docs/README.md) covers every endpoint with examples, and the [changelog](https://github.com/1sun12/PyBase/blob/main/CHANGELOG.md) what changed in each version.

## Contributing

Open tickets are [issues](https://github.com/1sun12/PyBase/issues), and [CONTRIBUTING.md](https://github.com/1sun12/PyBase/blob/main/CONTRIBUTING.md) explains how to pick one. To run the tests, you need [uv](https://docs.astral.sh/uv/):

```sh
uv run pytest
```

## Credits

PyBase reimplements the HTTP API and behavior of [PocketBase](https://pocketbase.io), created by Gani Georgiev, in Python, so clients written for it (including its official JS SDK) work against PyBase unchanged. The filter parser is a port of [fexpr](https://ganigeorgiev.com/fexpr), also by Gani Georgiev. PyBase is an independent project and isn't affiliated with or endorsed by PocketBase.

## License

MIT. See [LICENSE](https://github.com/1sun12/PyBase/blob/main/LICENSE). Notices for the ported work are in [THIRD_PARTY_NOTICES](https://github.com/1sun12/PyBase/blob/main/THIRD_PARTY_NOTICES).
