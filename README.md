<p align="center">
  <a href="https://github.com/1sun12/PyBase"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/hero.png" width="100%" alt="PyBase, a backend you extend in Python. The name stands on the PyBase dashboard, which shows a table of borrowed tools."></a>
</p>

<p align="center">
  <a href="https://github.com/1sun12/PyBase/actions/workflows/ci.yml"><img src="https://github.com/1sun12/PyBase/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-12161c" alt="Python 3.12 or newer">
  <a href="https://github.com/1sun12/PyBase/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-12161c" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/status-pre--alpha-ffd43b" alt="Status: pre-alpha">
</p>

<p align="center">
  <a href="https://github.com/1sun12/PyBase#demos">Demos</a> ·
  <a href="https://github.com/1sun12/PyBase#features">Features</a> ·
  <a href="https://github.com/1sun12/PyBase#get-started">Get started</a> ·
  <a href="https://github.com/1sun12/PyBase#the-dashboard">Dashboard</a> ·
  <a href="https://github.com/1sun12/PyBase#how-it-works">How it works</a> ·
  <a href="https://github.com/1sun12/PyBase#limits">Limits</a> ·
  <a href="https://github.com/1sun12/PyBase#documentation">Documentation</a>
</p>

# PyBase

Run `pybase serve` and your app has a database, a REST API, user accounts, file uploads, live updates and a dashboard. When you need logic of your own, you write it in a `main.py` next to your data.

> **Security warning (Posted: 12/25/2026):** v0.3.0, the current release, has known serious security flaws. Don't put it on the open internet. The fixes are already on `main` and are planned for release in v0.4.0. Before that release, we plan a security audit and several layers of testing.

> PyBase is pre-alpha. Expect breaking changes before 1.0. It hasn't had an independent security review, so early use is at your own risk. [What has been tested](https://github.com/1sun12/PyBase/blob/main/docs/Running.md)

## Demos

Three small apps in this repository use PyBase as their backend, with sample data included. [Try them](https://github.com/1sun12/PyBase/blob/main/demos/README.md)

### Fall Line, a ski game

<a href="https://github.com/1sun12/PyBase/blob/main/demos/README.md#fall-line-a-game"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/game-side.png" width="420" align="right" alt="The three best runs ski with you. Four skiers on a slalom course."></a>

Ski between the flags with the arrow keys, against the three best runs so far.

- PyBase stores every run with its path, so the others ski exactly as they did.
- Everyone shares one leaderboard, and new times appear on it while you watch.
- A Python hook works out the time itself and refuses runs that nobody can have skied.

[Play it](https://github.com/1sun12/PyBase/blob/main/demos/README.md#fall-line-a-game) or [read its `main.py`](https://github.com/1sun12/PyBase/blob/main/demos/game/main.py)

<br clear="both">

### Plot 14, a blog

<a href="https://github.com/1sun12/PyBase/blob/main/demos/README.md#plot-14-a-blog"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/blog-side.png" width="420" align="left" alt="New comments show up while you read. Three comments on a gardening blog, the newest one highlighted."></a>

A gardening blog whose editor is the PyBase dashboard. Write a post, add a picture, and it's online.

Comments appear without reloading the page, and a hook refuses links in them.

A post without a date is a draft. One with a future date appears at that time.

The server resizes the pictures, and Python renders the pages and an RSS feed.

[Open it](https://github.com/1sun12/PyBase/blob/main/demos/README.md#plot-14-a-blog) or [read its `main.py`](https://github.com/1sun12/PyBase/blob/main/demos/blog/main.py)

<br clear="both">

### Fridge Door, a to-do list for the desktop

<a href="https://github.com/1sun12/PyBase/blob/main/demos/README.md#fridge-door-a-to-do-list-for-the-desktop"><img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/todo-side.png" width="420" align="right" alt="Ben got the eggs. Ann’s list already knows. The same shopping list for Ben and Ann, with the eggs ticked off in both."></a>

A desktop app for the lists a shared flat needs. What Ben ticks off is ticked off in Ann's window at the same moment.

- People log in and see only their own lists. Access rules take care of that.
- The server notes who ticked something off, so nobody can do it in someone else's name.

[Start it](https://github.com/1sun12/PyBase/blob/main/demos/README.md#fridge-door-a-to-do-list-for-the-desktop) or [read its access rules](https://github.com/1sun12/PyBase/blob/main/demos/todo/migrations/1_setup.py)

<br clear="both">

## Features

### Data

| Feature | What it does |
|---|---|
| [Collections](https://github.com/1sun12/PyBase/blob/main/docs/Collections.md) | 14 field types with validation. Change them while the server runs. |
| [Records](https://github.com/1sun12/PyBase/blob/main/docs/Records.md) | List, view, create, update and delete over REST, with [filters](https://github.com/1sun12/PyBase/blob/main/docs/Filters.md), sorting, pagination and `expand`. |
| [Views](https://github.com/1sun12/PyBase/blob/main/docs/Views.md) | Read-only collections made from an SQL query. |
| [Batches](https://github.com/1sun12/PyBase/blob/main/docs/Batch.md) | Several changes in one transaction. |
| [Files](https://github.com/1sun12/PyBase/blob/main/docs/Files.md) | Uploads on records, with thumbnails and protected files. |

### Accounts and access

| Feature | What it does |
|---|---|
| [Logins](https://github.com/1sun12/PyBase/blob/main/docs/Auth.md) | Passwords, one-time codes by email, two-step login, and [OAuth2](https://github.com/1sun12/PyBase/blob/main/docs/OAuth2.md) with Google, GitHub or OpenID Connect. |
| [Email](https://github.com/1sun12/PyBase/blob/main/docs/Email.md) | Verification, password reset, email change and login alerts, over your SMTP server. |
| [Access rules](https://github.com/1sun12/PyBase/blob/main/docs/Overview.md#api-rules) | One each for list, view, create, update and delete, in the same language as the filters. |
| [Rate limits](https://github.com/1sun12/PyBase/blob/main/docs/Settings.md#rate-limits) | On by default in new installations, per action, path and audience. |

### Reacting to changes

| Feature | What it does |
|---|---|
| [Python hooks](https://github.com/1sun12/PyBase/blob/main/docs/Python.md#hooks) | Your code around records, logins, files and emails. |
| [Your own routes](https://github.com/1sun12/PyBase/blob/main/docs/Python.md#your-own-routes) | More endpoints on the same server. |
| [Realtime](https://github.com/1sun12/PyBase/blob/main/docs/Realtime.md) | Record changes over Server-Sent Events. The access rules decide who gets them. |
| [Webhooks](https://github.com/1sun12/PyBase/blob/main/docs/Webhooks.md) | Tell other services about record changes. |

### Operations

| Feature | What it does |
|---|---|
| [Backups](https://github.com/1sun12/PyBase/blob/main/docs/Backups.md) | Made in the dashboard or on a schedule, while the server runs. |
| [Scheduled jobs](https://github.com/1sun12/PyBase/blob/main/docs/Jobs.md) | Run a Python function every night, or every minute. |
| [Migrations](https://github.com/1sun12/PyBase/blob/main/docs/Migrations.md) | Repeat a change to the data on every server. |
| [Logs](https://github.com/1sun12/PyBase/blob/main/docs/Logs.md) | The requests and problems of the last days, with a filter. |

## Get started

### Install from pip / PyPI

PyBase is [`pybase-io`](https://pypi.org/project/pybase-io/) on PyPI, and needs Python 3.12 or newer. These steps use [uv](https://docs.astral.sh/uv/):

1. Make a folder for your project:

   ```sh
   mkdir my-app && cd my-app
   ```

2. Make a virtual environment and activate it:

   ```sh
   uv venv --python 3.12
   source .venv/bin/activate
   ```

   Activate it again in every new terminal. On Windows, that's `.venv\Scripts\activate`.

3. Install PyBase:

   ```sh
   uv pip install pybase-io
   ```

4. Create a superuser, with your own email address and password. This is your login for the dashboard:

   ```sh
   pybase superuser upsert EMAIL PASSWORD
   ```

5. Start the server:

   ```sh
   pybase serve
   ```

The dashboard is now at `http://127.0.0.1:8090/_/`, and the API at `http://127.0.0.1:8090/api/`. Data is kept in `./pb_data`. Change it with `--dir`, and the address with `--http`.

**Without uv**, use `python3 -m venv .venv` instead of `uv venv --python 3.12` in step 2, and `pip install pybase-io` in step 3.

### Create a collection

Use the dashboard, or `curl` and `jq`:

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

### Add your own Python

<img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/hook-side.png" width="420" align="right" alt="Your code runs in the middle of the save. A post goes in with only a title, and comes out with a slug.">

Put a `main.py` next to your data and restart the server. `pybase serve` loads it and uses the `app` it defines.

The example does two things:

- A hook gives every new post a slug, whether it comes from the API, the dashboard or your own code.
- A route of its own, `/api/stats`, counts the posts.

There are hooks around records, logins, files and emails, and `app.cron` runs functions on a schedule. [Python](https://github.com/1sun12/PyBase/blob/main/docs/Python.md) lists them all.

<br clear="both">

This is the whole `main.py`:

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

Create a post with only a title, and the slug is there:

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

## The dashboard

<img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/record-side.png" width="420" align="left" alt="See the request before you send it. The dashboard shows the JSON with the two fields that changed.">

Manage collections, records, access rules, logs, backups, webhooks and settings in the browser.

The top of each page shows the main API request behind it, and a form shows what it will send before you save, so you can do the same from your own code.

[Dashboard guide](https://github.com/1sun12/PyBase/blob/main/docs/Dashboard.md)

<br clear="both">

## How it works

1. A request passes the login check, CORS and the size limit.
2. The access rules decide what the caller may read or change.
3. Your Python hooks can change or refuse it.
4. SQLite reads or saves the data, in one folder. Once a change is committed, everyone who is subscribed gets it.

<img src="https://raw.githubusercontent.com/1sun12/PyBase/main/demos/marketing/how-it-works.png" width="100%" alt="The path of a request: your app, checks, access rules, your Python, SQLite. After the save, realtime sends the change back to everyone who subscribed, if the rules let them.">

### Works with existing clients

PyBase implements an existing, widely used backend API (see [Credits](https://github.com/1sun12/PyBase#credits)), so clients written for that API, including its official JavaScript SDK, work against PyBase unchanged.

## Limits

- **One process on one server.** SQLite has one writer, and realtime connections live in memory, so you can't add workers.
- **Files stay on the server's disk.** S3 isn't supported yet.
- **No HTTPS of its own.** Put a proxy such as Caddy or nginx in front of it.

[Running PyBase](https://github.com/1sun12/PyBase/blob/main/docs/Running.md) has the proxy setup, all known limits and a checklist for going online.

## Documentation

| Page | What it covers |
|---|---|
| [Getting started](https://github.com/1sun12/PyBase/blob/main/docs/GettingStarted.md) | From nothing to a small app, in about ten minutes |
| [Dashboard](https://github.com/1sun12/PyBase/blob/main/docs/Dashboard.md) | Collections, records and settings in the browser |
| [Python](https://github.com/1sun12/PyBase/blob/main/docs/Python.md) | Hooks, your own routes, and using the data from Python |
| [Running PyBase](https://github.com/1sun12/PyBase/blob/main/docs/Running.md) | Servers, proxies, backups, upgrades and a checklist |
| [API reference](https://github.com/1sun12/PyBase/blob/main/docs/README.md) | Every endpoint, with examples |
| [Changelog](https://github.com/1sun12/PyBase/blob/main/CHANGELOG.md) | What changed in each version |

## Contributing

Open tickets are [issues](https://github.com/1sun12/PyBase/issues), and [CONTRIBUTING.md](https://github.com/1sun12/PyBase/blob/main/CONTRIBUTING.md) explains how to pick one. To run the tests, you need [uv](https://docs.astral.sh/uv/):

```sh
uv run pytest
```

## Credits

PyBase reimplements the HTTP API and behavior of [PocketBase](https://pocketbase.io), created by Gani Georgiev, in Python, so clients written for it (including its official JS SDK) work against PyBase unchanged. The filter parser is a port of [fexpr](https://ganigeorgiev.com/fexpr), also by Gani Georgiev. PyBase is an independent project and isn't affiliated with or endorsed by PocketBase.

## License

MIT. See [LICENSE](https://github.com/1sun12/PyBase/blob/main/LICENSE). Notices for the ported work are in [THIRD_PARTY_NOTICES](https://github.com/1sun12/PyBase/blob/main/THIRD_PARTY_NOTICES).

## Star history

<a href="https://www.star-history.com/#1sun12/pybase&type=date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=1sun12/pybase&type=date&theme=dark&legend=top-left">
    <img src="https://api.star-history.com/chart?repos=1sun12/pybase&type=date&legend=top-left" width="600" alt="Chart of PyBase's GitHub stars over time">
  </picture>
</a>
