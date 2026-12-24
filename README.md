# PyBase

[![CI](https://github.com/1sun12/PyBase/actions/workflows/ci.yml/badge.svg)](https://github.com/1sun12/PyBase/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/1sun12/PyBase/blob/main/LICENSE)
![Status: pre-alpha](https://img.shields.io/badge/status-pre--alpha-orange)

**A backend you extend in Python.**

PyBase gives you a REST API over SQLite, user auth, realtime subscriptions and hooks written in Python, from a single command. It implements an existing, widely used backend API (see [Credits](https://github.com/1sun12/PyBase#credits)), so clients written for that API, including its official JavaScript SDK, work against PyBase unchanged.

> PyBase is pre-alpha (0.2.7). Expect breaking changes before 1.0. It hasn't had an independent security review, so early use is at your own risk. [What has been tested](https://github.com/1sun12/PyBase/blob/main/docs/Running.md)

## Features

- **Dashboard.** Manage collections, records, logs and settings in the browser.
- **Collections at runtime.** Define collections and their fields in the dashboard or through the API. 14 field types, with validation.
- **Views.** Read-only collections made from an SQL query, with the same API and rules.
- **REST API.** List, view, create, update and delete records. Filtering, sorting, pagination, `expand` and `fields` are included.
- **API rules.** Each collection has list, view, create, update and delete rules, written in the same filter language as queries.
- **Auth.** Password login, one-time codes by email, OAuth2 (Google, GitHub, OpenID Connect), two-step login, token refresh and superusers. Email verification, password reset, email change and login alerts, over your SMTP server. Tokens are JWTs that expire when the password changes.
- **Rate limits.** On by default for new installations, with rules per action, per path and per audience.
- **Files and batches.** Upload files to records, with thumbnails and protected files. Save several changes in one transaction.
- **Realtime.** Server-Sent Events push record changes to subscribers, filtered by the same rules.
- **Webhooks.** Tell other services about record changes.
- **Python hooks.** Hook into every step of a record's life, add your own routes, and run functions on a schedule.
- **Operations.** Backups on a schedule, logs, and migration files.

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

Log in, create a collection and read it back, here with `curl`:

```sh
TOKEN=$(curl -s -X POST http://127.0.0.1:8090/api/collections/_superusers/auth-with-password \
  -H "Content-Type: application/json" -d '{"identity":"EMAIL","password":"PASSWORD"}' | jq -r .token)

curl -X POST http://127.0.0.1:8090/api/collections -H "Authorization: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"posts","listRule":"","viewRule":"","fields":[{"type":"text","name":"title","required":true}]}'

curl http://127.0.0.1:8090/api/collections/posts/records
```

An empty rule (`""`) means anyone may use that operation. A missing rule (`null`) means only superusers may.

## Extend it in Python

Put a `main.py` next to your data. `pybase serve` loads it and uses the `app` it defines:

```python
from pybase import PyBase

app = PyBase()


@app.on_record_create("posts")
def slugify(e):
    e.record.set("slug", e.record.get("title").lower().replace(" ", "-"))
    e.next()  # continue the save; raise an error before it to refuse


@app.router.get("/api/hello/{name}")
def hello(e):
    return e.json(200, {"hello": e.request.path_params["name"]})


if __name__ == "__main__":
    app.start()  # the same as `pybase serve`
```

Hooks run in priority order. Code before `e.next()` runs before the action, and code after it runs once the action is done. `app.records("posts")` gives you the same create, update and delete pipeline from Python, hooks and validation included.

## Documentation

- [Getting started](https://github.com/1sun12/PyBase/blob/main/docs/GettingStarted.md): from nothing to a small app
- [Dashboard](https://github.com/1sun12/PyBase/blob/main/docs/Dashboard.md): manage everything in the browser
- [Python](https://github.com/1sun12/PyBase/blob/main/docs/Python.md): hooks, your own routes, and using the data from Python
- [Running PyBase](https://github.com/1sun12/PyBase/blob/main/docs/Running.md): servers, proxies, backups and a checklist
- [API reference](https://github.com/1sun12/PyBase/blob/main/docs/README.md): every endpoint, with examples

## How it works

A request first passes the login check, CORS and the size limit. Then the API rules decide what the caller may read or change, and a change runs through your Python hooks before it's saved in SQLite. Once it's committed, the realtime broker sends it to the subscribers.

PyBase runs as a single process. SQLite has one writer and a reader per thread, and the realtime broker lives in memory.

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

## Not supported yet

Storing files on S3.

## Development

```sh
uv run pytest                                 # the test suite
npm ci --ignore-scripts --prefix tests/sdk    # optional: enables the JS SDK test (Node 22.3+)
```

See [CHANGELOG.md](https://github.com/1sun12/PyBase/blob/main/CHANGELOG.md) for what changed in each version.

## Credits

PyBase reimplements the HTTP API and behavior of [PocketBase](https://pocketbase.io), created by Gani Georgiev, in Python, so clients written for it (including its official JS SDK) work against PyBase unchanged. The filter parser is a port of [fexpr](https://ganigeorgiev.com/fexpr), also by Gani Georgiev. PyBase is an independent project and isn't affiliated with or endorsed by PocketBase.

## License

MIT. See [LICENSE](https://github.com/1sun12/PyBase/blob/main/LICENSE). Notices for the ported work are in [THIRD_PARTY_NOTICES](https://github.com/1sun12/PyBase/blob/main/THIRD_PARTY_NOTICES).
