# Python

PyBase is a Python package, so you extend it in Python: react to changes, check data, add your own routes, or use the data from a script.

## The app file

`pybase serve` runs `main.py` from the current folder, if there is one, and uses the `app` in it. Pick another file with `--app`. The command stops with an error if the file has no `app`.

```python
from pybase import PyBase

app = PyBase()  # the data is in ./pb_data; PyBase("other") uses another folder

# hooks and routes go here

if __name__ == "__main__":
    app.start()  # python main.py does the same as pybase serve
```

Restart the server after a change.

One thing to know:

- `pybase superuser` and `pybase migrate` load the app file too, to use the same folders. They take `--app` and `--dir` like `pybase serve`.

`PyBase(webhook_hosts=["tasks.lan:3000"])` lets [webhooks](Webhooks.md#where-requests-may-go) reach a server on your own network.

## Hooks

A hook is a function that runs when something happens. It gets an event `e`, and **`e.next()` continues** with the other hooks and then the action itself.

```python
@app.on_record_create("posts")
def slug(e):
    e.record.set("slug", e.record.get("title").lower().replace(" ", "-"))
    e.next()  # the post is saved in here
    print("saved", e.record.id)
```

- Name one or more collections, or none for all of them: `@app.on_record_create("posts", "pages")`, `@app.on_record_create()`.
- Hooks run in the order they are defined. `priority=` changes it, and lower numbers run first: `@app.on_record_create("posts", priority=-10)`.
- Hooks are plain functions. `async def` isn't allowed.
- Hooks run in several threads, so protect your own shared variables with a lock.
- `e.extra` is a dict that the hooks of one event share: an earlier hook can leave something there for a later one.

### Refuse something

**Raise an error to refuse.** Don't just leave out `e.next()`: then nothing is saved, but the client still gets a success answer.

```python
from pybase.apis.errors import forbidden
from pybase.tools.validation import ValidationError, ValidationErrors


@app.on_record_create("posts")
def check(e):
    if "casino" in e.record.get("title").lower():
        raise ValidationErrors({"title": ValidationError("validation_spam", "Looks like spam.")})
    e.next()


@app.on_record_delete_request("posts")
def office_hours(e):
    if e.auth is None:
        raise forbidden("Log in to delete posts.")
    e.next()
```

| What you raise | What the client gets |
|---|---|
| `ValidationErrors({field: ValidationError(code, message)})` | 400 with the field in `data` |
| `bad_request(message)`, `unauthorized(...)`, `forbidden(...)`, `not_found(...)` from `pybase.apis.errors` | That status and message |
| Any other exception | 400 with a general message. The text of the exception isn't sent |

In a route of your own, a hook that raises any other exception gives a 500 instead, and the error is logged.

### Record hooks

They run for every change, whether it comes from the API, a batch or your own code. `e.record` is the record and `e.app` the app.

| Hook | When |
|---|---|
| `on_record_validate` | Before a create or update is checked |
| `on_record_create`, `on_record_update`, `on_record_delete` | Around the whole operation. The best place for most things |
| `on_record_create_execute`, `on_record_update_execute`, `on_record_delete_execute` | Around the database statement, after the checks |
| `on_record_after_create_success`, `on_record_after_update_success`, `on_record_after_delete_success` | After the change is committed. The place for emails and calls to other services |
| `on_record_after_create_error`, `on_record_after_update_error`, `on_record_after_delete_error` | After it failed. `e.error` is the exception |
| `on_record_enrich` | Before a record is sent to a client. Use `e.record.hide("field")` and `e.request_info.auth` |

The first three groups run inside a database transaction, and **no one else can write until it ends**. Keep them short, and never call another service in them. An error rolls everything back.

An error in an after-success hook gives the client a 400, although the change is saved. Catch your own errors there.

### Request hooks

They only run for API requests. Besides `e.record` and `e.collection`, they have `e.auth` (the logged-in record or `None`), `e.request` (a Starlette request) and `e.ip`.

| Hook | Extra |
|---|---|
| `on_records_list_request` | `e.records` |
| `on_record_view_request`, `on_record_create_request`, `on_record_update_request`, `on_record_delete_request` | |
| `on_record_auth_request` | Every login. `e.token`, `e.auth_method` |
| `on_record_auth_with_password_request` | `e.identity`, `e.password`. `e.record` is `None` for an unknown account |
| `on_record_auth_with_otp_request`, `on_record_request_otp_request` | `e.otp`, `e.password` |
| `on_record_auth_with_oauth2_request` | `e.provider_name`, `e.user`, `e.is_new`, `e.create_data` |
| `on_record_auth_refresh_request` | |
| `on_record_request_verification_request`, `on_record_confirm_verification_request` | |
| `on_record_request_password_reset_request`, `on_record_confirm_password_reset_request` | |
| `on_record_request_email_change_request`, `on_record_confirm_email_change_request` | `e.new_email` |
| `on_file_download_request` | `e.served_path`, `e.served_name` |
| `on_file_token_request` | `e.token` |
| `on_batch_request` | `e.batch`. Takes no collection |

### Other hooks

| Hook | When |
|---|---|
| `on_bootstrap` | While the app starts. The database is open after `e.next()` |
| `on_serve` | Before the server starts. `e.router` takes more routes |
| `on_mailer_send` | Every email. Change `e.message`, or send it yourself and leave out `e.next()` |
| `on_mailer_record_verification_send`, `..._password_reset_send`, `..._email_change_send`, `..._otp_send`, `..._auth_alert_send` | One kind of email. `e.record`, `e.message`, `e.meta` |

## Records

`e.record`, and everything `app.records()` returns, is a `Record`:

```python
record.id
record.get("title")
record.set("title", "New")
record.set("views+", 1)            # the same modifiers as in the API
record.collection["name"]
```

A `json` field comes back as text, so read it with `json.loads(record.get("options"))`. If nothing was saved in it, it's `None`. `set` takes the list or dict itself.

`app.records("posts")` gives you a collection. It runs the same checks and hooks as the API, but **no API rules**: your code may do everything.

```python
posts = app.records("posts")
post = posts.create({"title": "Hello", "author": user_id})
posts.update(post.id, {"title": "Hello again"})
post = posts.get(post.id)          # LookupError if it doesn't exist
posts.delete(post.id)
recent = posts.all(filter="views > 10", sort="-created")
```

`all()` loads every matching record. Never put text from a user into its filter.

To save several things together, or not at all. Records that you load inside the block can't be changed by anyone else until it ends, so this is also the way to change a counter safely:

```python
with app.db.write():
    app.records("orders").create({"total": 10})
    app.records("stock").update(item_id, {"count-": 1})
```

Files:

```python
from pybase.tools.filesystem import File

app.records("docs").create({"title": "Report", "attachment": File.from_path("report.pdf")})
```

Email, through the [SMTP settings](Email.md#set-up-smtp):

```python
from pybase.tools.mailer import Message

app.send_mail(Message(to=["ann@example.com"], subject="Hi", html="<p>Hello Ann</p>"))
```

## Your own routes

```python
from pybase.apis.errors import not_found
from pybase.apis.middlewares import require_auth, require_superuser
from pybase.apis.router import bind_body


@app.router.get("/api/hello/{name}")
def hello(e):
    return e.json(200, {"hello": e.request.path_params["name"]})


@app.router.post("/api/posts/{id}/like")
def like(e):
    require_auth(e)  # 401 for guests; require_superuser(e) lets only superusers in
    try:
        post = e.app.records("posts").get(e.request.path_params["id"])
    except LookupError:
        raise not_found() from None
    body = bind_body(e, "Invalid body.")  # JSON or a form; uploads are in e.files
    e.app.records("posts").update(post.id, {"likes+": int(body.get("count") or 1)})
    return e.no_content()
```

- There are `get`, `post`, `put`, `patch` and `delete`. A handler is a plain function. It returns `e.json(status, data)`, `e.no_content()` or any Starlette response.
- `e.auth`, `e.request`, `e.app`, `e.files` and `e.ip` work as in request hooks. Query parameters are in `e.query`, as a `dict` with the first value of each. API rules and PyBase's own routes use the same value. `e.request.query_params.getlist(name)` has all values.
- **Your routes aren't protected by API rules.** Check who is calling, and what they send.
- Built-in routes win over yours, and the server logs a warning at startup about a route that is never called. Use paths that don't exist yet, and change built-in ones with a hook.
- [Rate limits](Settings.md#rate-limits) cover your routes, too.
- Below `/api/`, a request with an unknown `Authorization` token gets 401 before your handler runs. Routes outside `/api/` (for example `/webhooks/...`) may use their own scheme, such as Basic auth.

### When something goes wrong

Raise an `ApiError` (`bad_request()`, `not_found()` and so on) to answer with an error. A record or collection that isn't found is a 404, and a record that fails validation is a 400 with the field errors.

Any other exception in your route is a bug: the client gets a 500, and the traceback is logged as an error.

## Scheduled jobs

`app.cron.add(id, expression, function)` runs a function on a schedule while the server runs. See [Scheduled jobs](Jobs.md).

## Migrations

`app.import_collections(collections, delete_missing=False)` creates and changes collections, like the [import endpoint](Collections.md#import-collections). A migration file runs once on every server, for example to do that or to fill a new field. See [Migrations](Migrations.md).

## Scripts

A script can use the data directly, without a server:

```python
from pybase import PyBase

app = PyBase()
app.bootstrap()
try:
    for user in app.records("users").all("verified = false"):
        print(user.get("email"))
finally:
    app.close()
```

Reading next to a running server is fine, and so are short writes. Clients of the server get no realtime events for changes made by a script.

## What is stable

PyBase is pre-alpha. The names on this page are meant to stay, but may still change before 1.0. The [changelog](https://github.com/1sun12/PyBase/blob/main/CHANGELOG.md) lists every change. Anything that isn't documented here may change at any time.
