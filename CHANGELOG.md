# Changelog

All notable changes to PyBase (`pybase-io` on PyPI) are recorded here. The project follows [Semantic Versioning](https://semver.org/). While it's on 0.x, changes that break API compatibility may happen, and each one is listed here.

## 0.3.1

Security fixes. Please update if other people can reach your PyBase.

### Before you upgrade

**If PyBase runs behind a proxy such as nginx, Caddy or Cloudflare, set [`trustedProxy`](https://github.com/1sun12/PyBase/blob/main/docs/Settings.md#behind-a-proxy) in the settings.** The proxy also has to send the visitor's address in a header. Caddy and Cloudflare do that on their own, but nginx only if you configure it as in [Running](https://github.com/1sun12/PyBase/blob/main/docs/Running.md). Without these two steps:

- All visitors seem to have the same address, so they share the new limits for emails and realtime connections below.
- OAuth2 logins in a popup ask for a confirmation each time, if the proxy adds a header such as `X-Forwarded-For`. **If it adds none, PyBase can't notice the proxy, and these logins aren't protected** (see Security).

**If a backup script or web server reads `pb_data` as another account of the machine, put it in the group of these files, or run it as PyBase's own account.** When PyBase starts, it now takes away everyone else's rights to the databases, `storage` and `backups`. A new data folder is only for the account that runs PyBase.

These things behave differently:

- **Filters and rules** with half a comparison before a bracket are refused, such as `a = (b = 1)` or `a = 1 (b = 2)`. Before, the first one was read as `b = 1` and the second one as `a = 1 && b = 2`. A rule that was saved like that now lets nobody in but superusers. The server still starts, and its log names the rule at every start until you correct it.
- **Rules for creating, changing and deleting** are checked a second time right before the record is saved. This second check sees what your hooks have saved in the meantime. If it takes longer than 3 seconds, the request is refused as if the rule forbade it.
- **Repeated query parameters and headers:** the first value counts, as on the reference server. Before, it was the last one. For query parameters this is so in rules and in everything PyBase reads itself, for headers in rules. In your own routes, `e.query` is new and has these values.
- **Batch:** the `headers` of a request in a batch can only add headers. They no longer replace those of the batch request itself. The client still chooses the ones it adds, there and in the options of a realtime subscription. So a rule shouldn't trust a header that your proxy only sets sometimes: let it always set or remove that header.
- **Realtime:** the real headers of a subscription request win over the `headers` in its options. One IP address can have 1000 connections open, and all together 10,000, or fewer if the system allows PyBase few open files. Further ones get 429.
- **`expand`** stops after 30 seconds in total. Paths that aren't loaded by then are left out, and the log says so. An `on_record_enrich` hook runs once for a related record, not once for each path that leads to it.
- **Thumbnails** are only made of images with at most 25 million pixels, 12.5 million for WebP and 50 million for JPEG. For thumbnails larger than half of a JPEG, its limit is 25 million too. Before, it was 100 million for all of them. Of a larger image, you get the original. Thumbnails that exist already stay.
- **Uploads** get 507 while the disk has less than 200 MB left.
- **Protected files and API answers** aren't kept by browsers and proxies any more. A route of your own can still set its own `Cache-Control`.
- **Wrong passwords:** a device that an account has logged in from before now has a limit too, 50 an hour. A wrong password when changing the password or confirming a new email address counts as a failed login. All of these can now give 429.
- **Superusers** can't set one of the most common passwords any more, such as `password123`. One that is in use keeps working.
- **One-time codes:** a code whose 5 attempts are used up gives 400 `Invalid or expired OTP.`, like a wrong one. Before, it was a 429. Codes need at least 6 digits. A collection with shorter ones keeps working, but its code settings can only be changed together with the length, and it can't be imported as a new one.
- **Emails** have new limits per hour. For all of them, `ann.lee+shop@example.com` and `annlee@example.com` count as the same address, and an IPv6 address counts as its /64 network.
  - Email changes: 5 for one new address and 20 from one IP address, on top of the 5 for one user. Further requests get 429.
  - Accounts that aren't verified: 5 verification emails, 5 password resets and 5 login alerts for one address, and 20 one-time codes. One IP address can cause 100 of each kind. Emails past these limits aren't sent, and the answer stays the same.
- **The request log** always stores the ids of superusers, and the id of the account that a failed login was for, also while `logs.logAuthId` is off.
- **Minimum versions:** pillow 13.0, pyjwt 2.15 and python-multipart 0.0.31.

### New

- `POST /api/collections/{collection}/logout-everywhere` ends all logins of the account that sends it.
- With `smtp.requireTLS`, no email is sent over a connection that isn't encrypted. It's off by default, and the dashboard doesn't show it yet.
- [SECURITY.md](https://github.com/1sun12/PyBase/blob/main/SECURITY.md) says how to report a security hole privately.

### Security

- **OAuth2:** behind a proxy that `trustedProxy` doesn't cover, a login could be passed on to someone else without a warning. The popup now asks for a confirmation there, if the proxy adds a header such as `X-Forwarded-For`. Behind an nginx that adds none, logins are only protected once it sends the header and `trustedProxy` is set.
- **API rules** such as "one vote for each user" or `stock > 0` could be passed by several requests at the same moment.
- **A mistyped API rule** could let in more people than it seemed to, because half a comparison before a bracket was ignored.
- **Rules that check a header** set by a proxy could be misled from inside a batch, and by the options of a realtime subscription.
- **Emails:** PyBase could be made to send many emails to someone who never asked for them.
- **One-time codes:** the answer could show whether an account exists.
- **Passwords** could be guessed without a limit in some places.
- **Realtime connections** of one address could use up all connections of the server, and uploads could fill its disk.
- **The data folder** could be read by other accounts of the same machine, and a protected file could stay in the cache of a browser or proxy.
- **Thumbnails** of small files with very many pixels could use up the server's memory.
- **`expand`** with many back relations could keep a worker busy for minutes ([#143](https://github.com/1sun12/PyBase/issues/143)).
- PyBase's own build uses fixed versions of every GitHub Action, and gives them fewer permissions.

## 0.3.0

The first version on PyPI: `pip install pybase-io`. It adds a dashboard, logs, backups, scheduled jobs, webhooks, migrations and an SQL console. It also fixes what PyBase's own attack tests and two reviews of the whole code found. It includes the work planned as 0.2.8 and 0.2.9, which were never released on their own.

### Before you upgrade

Make a copy of `pb_data` first. The first start changes stored data once: lists and `json` values get a form that can be searched, and field settings with a wrong type are corrected. `updated` stays the same.

These things behave differently:

- **Logging is on.** Every request is stored in `pb_data/auxiliary.db` for 5 days, with the visitor's IP address. Change this with `logs` in the settings.
- **Settings that were stored but did nothing now work:** `superuserIPs`, `backups.cron` and `logs`. If your list of superuser addresses is wrong, correct it with `pybase superuser ips` on the server.
- **A folder called `migrations`** where you start PyBase is used now, and a `.py` file in it without `up(app)` stops the start.
- **An app file without `app`** stops the command with an error, also `./main.py`. Before, an empty server started.
- **Views that read secrets are closed at startup.** They get `null` as their rules, and the log says which ones and what the rules were.
- **Filters and sorting by clients** (superusers and API rules aren't affected):
  - Only related records that their `listRule` shows are looked at. A record that points to a hidden one now stays in the list, as if the relation were empty.
  - An email whose `emailVisibility` is off counts as empty.
  - A `password` field returns 400.
- **`expand`** through a relation that the visitor may not follow gives `"expand": {}` instead of no `expand` key.
- **Field patterns** with lookarounds, backreferences, atomic groups or possessive repeats are refused, and so are very large ones. A stored one keeps loading, but values of its field can't be saved until you change it.
- **Field settings must have the right type.** `"cascadeDelete": "false"` as text returns 400.
- **`url` fields** refuse `javascript://` addresses and backslashes. `onlyDomains` and `exceptDomains` ignore the port, the user name, and upper and lower case.
- **Your own routes:** an unexpected error is a 500 and is logged. Before, it was a 400. This includes a `ValueError` from a bad filter.
- **Hooks:**
  - `e.record.hide("field")` in an enrich hook also hides the field from superusers.
  - What a hook sets wins over `field+` and `field-` in the request.
  - In a cascade delete, the code after `e.next()` runs for a record before the records below it are deleted.
- **More answers can be a 400:** a wrong `?fields=` on a `POST` or `PATCH`, a number that is too large, a form upload that was cut off, and a broken `PATCH` body for a record that doesn't exist.
- **Uploaded scripts are sent as plain text**, so a website can't load its own scripts from the file storage.
- **Redirects** that add or remove a slash at the end name only the path.
- **A token that your app signs itself** needs a numeric `exp`.
- **Requests in a batch** can't set the `trustedProxy` headers.

### New

- **Dashboard** at `/_/` for superusers: collections with their fields, indexes, rules and login options, records, settings, logs, backups, jobs, webhooks and SQL. See [Dashboard](https://github.com/1sun12/PyBase/blob/main/docs/Dashboard.md).
- **Backups:** make, list, download, upload, delete and restore them under `/api/backups`, by hand or on a schedule. If the server can't start with a restored backup, it brings the old data back.
- **Logs:** requests and messages of the `pybase` loggers are stored, without login tokens and passwords. Superusers read, count and clear them under `/api/logs`.
- **Scheduled jobs:** `app.cron.add(...)` runs a Python function on a schedule. PyBase uses it to delete old logs and expired codes, and to look after its databases.
- **Webhooks:** signed requests to other services when records change. Failed ones are sent again for about an hour, and there is a history of 7 days. They can only reach the public internet, unless the app file allows a host with `webhook_hosts`.
- **Migrations:** `pybase migrate create`, `up` and `down` run Python files once per data folder. `pybase migrate collections` writes the collections into such a file, and `app.import_collections(...)` imports them.
- **SQL:** `POST /api/sql` runs one `SELECT`, `INSERT`, `UPDATE` or `DELETE` for a superuser. Passwords, token keys and PyBase's own tables can't be read.
- **`superuserIPs`** limits superusers to chosen addresses and subnets.
- `GET /api/health` tells superusers which address and proxy header PyBase sees, and whether a backup can be made.
- `pybase superuser` loads the app file, so it uses the same data folder. It takes `--app`.
- The app file can import the files next to it.
- `--http` takes IPv6 addresses in brackets.
- `autogeneratePattern` understands `\d` and `\w`.
- A route of your own that a built-in one hides gives a warning at startup.

### Security

- **Hidden data could be worked out** through filters and sorting over relations, hidden emails, `password` fields, `expand`, broken `PATCH` requests and requests for one-time codes.
- **Views:** a `FULL JOIN`, `USING` or `NATURAL` join could read password hashes, token keys and the settings. Views stored by versions before 0.2.7 still could, too.
- **Realtime:** a cascade delete sent hidden records to subscribers, and a login that had ended could come back.
- **Password guessing:** failed logins are limited per account, also when they come from many addresses. Devices that the owner used before aren't blocked. Strangers can no longer use up an account's emails with codes.
- **OAuth2:** avatar downloads can't reach your own network, slow providers can't hold a worker, ID tokens that aren't valid yet are refused, and the client secret can't get into the log.
- **Overload:** the workers and the memory for large requests are shared between addresses. Field patterns can't take exponential time. Checks of rules, realtime filters and unread realtime events have limits.
- **Superusers** can no longer break logins or other tables with index names, a collection called `json_each`, or ids such as `../../x` in an import.
- **Still open:** a request that expands back relations can keep a worker busy for minutes ([#143](https://github.com/1sun12/PyBase/issues/143)).

### Fixed

- Changes made at the same time no longer undo each other: collections, settings, and uploads with `file+`.
- An account that is deleted and created again in one batch keeps its files.
- Rules, `:changed` and search are right for fields with several values and for `json` fields, also with letters such as `é`.
- A filter works whichever relation it names first.
- Passwords longer than 72 bytes work. Only the first 72 bytes count.
- Long cascades can be deleted.
- SIGTERM no longer loses emails that are waiting, and open realtime streams no longer delay a stop. Other requests get 10 seconds to finish.
- One broken view no longer blocks every import. A slow view query no longer keeps others from saving, except for up to 1 second in an import.
- `:excerpt()` is fast on large HTML, and keeps the text after an image.
- Thumbnails are never served half finished, and those of 16-bit gray images keep their brightness.
- A header that isn't UTF-8 no longer causes a 500.

## 0.2.7 (M13)

Catches up with the reference server's releases up to 0.43.3, and fixes the findings of the last review.

- **Security: hidden relations aren't expanded for non-superusers.** `expand` showed the linked record of a `hidden` relation field, or of a back relation through one, to anyone who could read both records.
- **Security: a collection named like the server's internal query names** (for example `__collection_posts`) broke its own list. Those names now use a character that collection and field names can't contain.
- **Security: files of a new record.** A new record whose id is taken, empty or invalid is refused before any of its files are written, also when validation is skipped. A stored file is never overwritten. Deleting a record and creating the same id in one batch no longer deletes the new record's files.
- **A save writes only the fields it changed.** Before, an edit that overlapped another request wrote back everything it had loaded: it could undo a password change, and delete a file that the other request had added. Modifiers such as `{"views+": 1}` are now exact under load.
- **Unknown or expired tokens get 401** on every `/api/` endpoint, like the reference server. Before, they ran as a guest. A custom `load_auth` still runs first, and your own routes outside `/api/` may use their own `Authorization` scheme.
- **One-time codes:** when the newest code has used up its guesses, a new request sends a new code instead of the dead one. At most 20 codes are emailed per account per hour, and at most 5 of them to requests from one IP address.
- **OAuth2:** a popup that finishes the login from another IP address now asks the user to confirm, instead of failing (`POST /api/oauth2-redirect/confirm`).
- **Realtime:** a subscription request may come from another address than the stream, as long as the login is the same. Superusers may filter on hidden fields.
- `HEAD` requests count as `GET` in rate limits. Realtime logins are ended correctly after a collection is renamed. Deleting an auth collection deletes its codes, MFA, devices and OAuth2 links. Provider responses and avatars must arrive within 30 seconds in total.
- Hooks: `e.extra` is a dict the hooks of one event share. A list or dict changed in place on a record is saved.
- Email without HTML is sent as plain text, without an empty HTML part.
- **Security: a view can't read secrets.** Its query may no longer read password fields, `tokenKey`, the settings, the collection definitions (they hold the OAuth2 client secrets), the one-time code, MFA, device and OAuth2 link tables, `sqlite_master`, or pragma functions. Before, a view with a public rule could show them to anyone. This differs from the reference server on purpose.
- A new or changed value of a text field with a `pattern` may have at most 255 characters.
- A batch stops a database query that is still running when its `timeout` is up. Before, the timeout was only checked between requests. Once SQLite has rolled a transaction back, every further write in it fails, also raw SQL in a hook that caught the error.
- The package is now called `pybase-io`. `import pybase` and the `pybase` command are unchanged.
- Development: ruff and pyright run in CI.

## 0.2.6 (M12)

- **View collections:** a collection of type `view` shows the result of an SQL query through the normal record API, with rules, filters, sorting, `expand` and files. Its fields are worked out from the query, and follow the collections it uses.
- `POST /api/collections/meta/dry-run-view` shows the fields and a few records of a query without saving it.
- **Import:** `PUT /api/collections/import` creates and updates many collections at once, all or nothing. With `deleteMissing`, it also deletes what isn't in the list. A field that only has a new id keeps its data.
- **Queries are stopped after 30 seconds.** Before, one slow filter from a guest could keep the server busy for as long as it took.
- A collection that a view uses can't be deleted, and a field that a view uses can't be removed or renamed.
- Docs: the filter page was wrong about lists. `tags ?= "news"` doesn't match an item, `tags:each ?= "news"` does.
- A collection error from SQLite is now reported instead of a general message.

## 0.2.5 (M11)

- **One-time codes:** `request-otp` emails a code and `auth-with-otp` logs in with it. Each code works once and allows 5 guesses in total, from any address.
- **MFA (two-step login):** with `mfa.enabled`, a login must be completed with a second method. `mfa.rule` limits it to some records. **Before this version the setting was accepted but ignored**, so a password alone was enough.
- **OAuth2:** log in with Google, GitHub or any OpenID Connect provider (`oidc`, `oidc2`, `oidc3`), with sign-up, account linking, field mapping and the JS SDK's popup flow. Only email addresses the provider has verified are used.
- An unverified account is cleaned when its real owner first proves the address: the old password, sessions and OAuth2 links stop working.
- **Impersonation:** superusers get a token for any auth record with `impersonate/{id}`. It can't be refreshed.
- Turning on one-time codes for `_superusers` also turns on MFA for them. `pybase superuser otp EMAIL` makes a code on the server, for when email doesn't work.
- OAuth2 client secrets are kept when a collection is saved without them.
- New hooks: `on_record_request_otp_request`, `on_record_auth_with_otp_request`, `on_record_auth_with_oauth2_request` and `on_mailer_record_otp_send`.

## 0.2.4

- **Rate limits**, set in `rateLimits` in the settings: rules per action (`*:auth`, `posts:create`), path or path prefix, for everyone, guests or logged-in users. Too many requests get 429. Superusers and `excludedIPs` aren't limited. The items of a batch count one by one, and an IPv6 /64 counts as one client.
- **They are on by default for new installations.** Existing ones keep what they have, so turn them on yourself: `PATCH /api/settings` with `{"rateLimits": {"enabled": true}}`.
- **Security:** a user can ask for at most 5 email changes per hour, whatever the settings say. Before, the endpoint could be used to send mail to any number of addresses.
- **Behind a proxy:** set `trustedProxy.headers`, for example to `["X-Forwarded-For"]`. PyBase no longer trusts that header on its own, because a client could fake its address with it. Without the setting, all visitors of a proxy share one limit.
- Logins and rate limits are checked before the request body is read.

## 0.2.3 (M10)

- **Email:** set up an SMTP server in the settings (`smtp`), and test it with `POST /api/settings/test/email`. The connection is encrypted whenever the server supports it, and the SMTP password is never sent unencrypted to another machine.
- **Verification, password reset and email change** for every auth collection: the `request-*` and `confirm-*` routes the JS SDK uses. Requests answer the same whether or not the account exists, and the same email isn't sent twice within 2 minutes.
- **Login alerts:** a login from a new device emails the owner, if `authAlert` is enabled on the collection and SMTP is set up. Changing the password forgets the known devices.
- A small page at `/_/` handles the links in the default emails, so they work without a frontend. Change the collection's templates to use your own pages.
- From Python: `app.send_mail(Message(...))`, with `Message` from `pybase.tools.mailer`.
- New hooks: `on_mailer_send`, one `on_mailer_record_*_send` per kind of email, and one for each of the six new routes.
- **Security:** an `authRule` now sees `@request.context = "password"` and the request body on password logins. Before, a rule using them could let in a login it should refuse.
- **Security:** emails, ids, names and pattern-checked text no longer accept a trailing line break. It allowed a second account with the same address.

## 0.2.2 (M9)

- **Files:** file fields accept uploads (multipart), with size, count and content type checks. `field+`, `+field` and `field-` add and remove files. Replaced files, and the files of deleted records and collections, are removed once the change is committed. A failed save leaves no files behind. Files are kept in `pb_data/storage`, on local disk only.
- `GET /api/files/{collection}/{record}/{name}` serves files, with range requests and `?download=1`. Only images, audio, video and PDFs are shown in the browser. Everything else is sent as a download.
- Thumbnails with `?thumb=100x100`, or any size listed in the field's `thumbs`.
- Protected files need a short-lived token from `POST /api/files/token` and follow the collection's view rule.
- From Python: `record.set("doc", File.from_path("report.pdf"))`, with `File` from `pybase.tools.filesystem`.
- **Batch:** `POST /api/batch` creates, updates, upserts and deletes records in one transaction, uploads included. It's off until you enable it in the settings.
- **Settings:** `GET` and `PATCH /api/settings` for superusers. Secrets are never returned. Settings whose feature doesn't exist yet can't be turned on.
- The body limit of a collection's record routes grows with its file fields. Form values over 1 MiB are accepted.
- New hooks: `on_file_download_request`, `on_file_token_request` and `on_batch_request`.
- A plain file name can no longer be written to a file field unless the record already has that file.
- New runtime dependency: `Pillow`, for thumbnails.

## 0.2.1

Security and data loss fixes. Upgrade if you run 0.2.0 or earlier.

- **Security:** a forged token could give anyone superuser access. Token ids must now be strings, so nothing in an unverified token is used as a collection.
- **Data loss:** the `id` and `created` values in a collection request can no longer overwrite a different collection. A stored collection keeps its id, and its dates are set by the server.
- The `_superusers` collection can't be changed in a way that locks every superuser out: its rules are fixed, and password login stays on.
- Auth options are checked by type. Token secrets must be 30 to 255 characters, and token durations 10 to 94670856 seconds.
- JSON with `NaN`, `Infinity`, broken Unicode or extreme nesting is refused. One such record could break the list for everyone.
- Database connections of finished threads are closed, so open files no longer grow without limit.
- A failed commit is rolled back and runs the error hooks, and later writes keep working. An error in an after-success hook no longer also fires the error hook.
- After-success hooks and realtime broadcasts run after the write lock is released. Realtime checks access on exactly the version of the record it sends, and a login revoked by an update no longer receives that update.

## 0.2.0

- The first complete draft: collections, records, filters and API rules, auth, realtime, expand, multipart bodies, `pybase serve` and Python hooks.
- A full README with a quickstart, a hooks example and an architecture diagram.

## 0.1.5 (M8)

- `?expand=` on record lists, views, auth responses and realtime events: single and multiple relations, nested paths (`post.author`) and back relations (`comments_via_post`), up to 6 levels. Each related record must pass its collection's view rule.
- Request bodies can be `multipart/form-data` or `application/x-www-form-urlencoded`, including the JS SDK's `@jsonPayload` parts. Form values are read as booleans and numbers only when that loses nothing (`"007"` stays a string). File uploads return 400 until file storage is supported.
- `pybase serve` (`--http`, `--dir`, `--app`) runs the server. It loads `./main.py` if present and uses the `app` it defines. It prints how to create the first superuser if there is none.
- `from pybase import PyBase`: an app with `app.router` for custom routes, `app.start()`, and the `@app.on_bootstrap()` and `@app.on_serve()` hooks.
- Messages for a missing collection, and the `params` of length errors, now match the reference server.
- New runtime dependency: `python-multipart`.

## 0.1.4 (M7)

- Realtime over Server-Sent Events: `GET /api/realtime` opens the stream, and `POST /api/realtime` sets a client's subscriptions (`posts/*`, `posts/RECORD_ID`, with optional `?options=` for `filter`, `fields`, query and headers).
- Record creates, updates and deletes are broadcast after their transaction commits. Each client only gets records its subscription rule allows: the view rule for `posts/RECORD_ID`, the list rule for `posts/*`.
- A client's auth is dropped when its record is deleted, its password or email changes, or its collection's token secret is rotated.
- Connections close after 5 idle minutes or 30 minutes in total; the JS SDK reconnects on its own.
- The JS SDK test now subscribes and checks live events. CI pins Node 24 for it.

## 0.1.3 (M6)

- Auth tokens: HS256 JWTs signed with the record's `tokenKey` plus the collection secret, so a password or email change logs out earlier sessions. An invalid or expired token is treated as a guest, never an error.
- The `Authorization` header (raw token or `Bearer <token>`) now authenticates every request. `e.auth` is the authenticated record.
- Auth routes on every auth collection: `auth-with-password`, `auth-refresh` and `auth-methods`. The collection's `authRule` is checked on login.
- New hooks: `on_record_auth_request`, `on_record_auth_with_password_request` and `on_record_auth_refresh_request`.
- `pybase superuser upsert EMAIL PASSWORD` creates or updates a superuser. `--dir` picks the data directory.
- The JS SDK test now logs in as a superuser and a user, and sets up its collections through the API.
- New runtime dependency: `PyJWT`.

## 0.1.2 (M5)

- Records:
  - The Record model, with field modifiers (`views+`, `tags+`, `+tags`, `tags-`).
  - The save and delete pipeline with every record hook, in a fixed order. Success hooks wait for the outer transaction to commit.
  - Relation cascades on delete.
- The record API: list, view, create, update and delete under `/api/collections/{collection}/records`.
  - Rule semantics: 403 when a rule is nil, 404 when a view, update or delete rule doesn't match, 400 when the create rule fails.
  - Hidden fields are kept from non-superusers, and auth records get the password confirmation checks.
  - `?fields=` picks which keys a response contains, including `:excerpt`.
- `app.records("posts")` runs the same pipeline from Python, and `@app.on_record_create("posts")`-style decorators bind hooks.
- The official JS SDK (0.29.0) now runs against PyBase in the test suite.
- New runtime dependency: `bcrypt`. It also reads `$2a$` password hashes written by Go servers.

## 0.1.1

- Version renumbered from 0.0.4 at the maintainer's request. No code changes.

## 0.0.4 (M4)

- The filter language: a port of the fexpr parser that passes its upstream tests, and the filter-to-SQL rules. That includes the `?` any-match operators, NULL and empty string treated as equal, LIKE escaping, the `@now`-style macros, and `strftime` and `geoDistance`. Every value is a bound parameter.
- Sorting (including `@random` and `@rowid`) and pagination with the standard limits.
- The record field resolver for filters and API rules:
  - relation paths (`author.name`), multi relations with all-match and any-match semantics, and back relations (`comments_via_post`);
  - `:each`, `:length`, `:lower`, `:isset` and `:changed`;
  - `@request.auth`, `@request.body`, `@request.query` and `@request.headers`;
  - `@collection` joins, with the list rules of joined collections applied.
- Collection API rules are checked when a collection is saved. `GET /api/collections` now supports `filter`.

## 0.0.3 (M3)

- All 14 field types, with the API's validation error codes and messages.
- Collections: create, update and delete, with the full validation rules and record table sync (added, dropped and renamed columns, single and multiple value changes, indexes).
- The HTTP layer on Starlette: the API error format, CORS, security headers, a 32 MiB body limit and `GET /api/health`.
- The collections API (`/api/collections`): list (sort and pagination; filter comes in 0.0.4), view, create, update, delete, truncate and `meta/scaffolds`. Superuser login arrives in 0.0.6.
- New runtime dependencies: `starlette` and `uvicorn`.

## 0.0.2 (M2)

- `pybase.core.db`: SQLite with the standard pragmas, one locked writer and a reader per thread. Requires SQLite 3.38 or newer.
- System migrations that write the v0.40.6 `data.db` schema: `_params`, `_collections`, `_migrations`, `_superusers`, `users`, `_mfas`, `_otps`, `_externalAuths` and `_authOrigins`.
- PyBase opens an existing v0.40.6 `pb_data` without migrating it. Data in an older format is refused with a message to upgrade it first.

## 0.0.1 (M0 + M1)

- Project scaffold, packaging and CI.
- `pybase.tools.hook`: the hook engine (priority ordering, `e.next()` chains, tag filtering).
