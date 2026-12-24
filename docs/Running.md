# Running PyBase

PyBase is **pre-alpha**. It hasn't had a security review yet, so don't use it for data that matters.

## Commands

| Command | What it does |
|---|---|
| `pybase serve` | Starts the server |
| `pybase superuser upsert EMAIL PASSWORD` | Creates a superuser, or changes its password |
| `pybase superuser otp EMAIL` | Makes a one-time code for a superuser, for when [two-step login](Auth.md#superusers) is on and email doesn't work |
| `pybase superuser ips [ADDRESS ...]` | Limits superusers to [these IP addresses and subnets](Settings.md#superuser-addresses), or allows every address again if you give none. Restart the server afterwards |
| `pybase migrate create NAME`, `collections`, `up`, `down [COUNT]` | Writes, runs or undoes [migration files](Migrations.md) |
| `pybase --version` | Shows the version |

| Option | Default | |
|---|---|---|
| `--dir` | `pb_data` | The data folder. For every command |
| `--http` | `127.0.0.1:8090` | The address to listen on. For `serve`. Use `0.0.0.0:8090` to accept other machines |
| `--app` | `main.py`, if it exists | Your [app file](Python.md#the-app-file). For `serve`, `superuser` and `migrate` |

A password on the command line can end up in your shell's history. Most shells skip a command that starts with a space.

## Dashboard

`pybase serve` also serves a dashboard for superusers at `/_/`, by default `http://127.0.0.1:8090/_/`. It's at an early stage: you can create, change, empty and delete collections with their fields, indexes, API rules and login options, look through, filter and sort their records, create, edit and delete them, read the [logs](Logs.md), run [SQL](SQL.md), make and restore [backups](Backups.md), start [jobs](Jobs.md), set up [webhooks](Webhooks.md), and change the [settings](Settings.md).

- You log in with the email and password of a superuser. If [two-step login](Auth.md#superusers) is on, a code from your email comes next. If the email doesn't arrive, run `pybase superuser otp EMAIL` on the server, and enter the code and its ID under "No email?".
- The form of a record only sends the fields you changed, and shows the request before you save. Dates are in the time zone of your browser.
- A collection's form has its [API rules](Overview.md#api-rules). Opening a rule to everyone asks you first. For a [view](Views.md), "Try the query" shows the fields and some records without saving.
- The login belongs to the browser tab. It ends when you close the tab, and is renewed while you use the dashboard.

## On a server

Run **one process** per data folder. Realtime connections and rate limits are kept in its memory, so there are no workers to add.

PyBase has no HTTPS of its own. Put a reverse proxy in front of it, let PyBase listen on `127.0.0.1`, and tell it about the proxy.

With [Caddy](https://caddyserver.com), HTTPS included:

```
example.com {
    reverse_proxy 127.0.0.1:8090
}
```

With nginx, turn buffering off, or realtime events arrive late:

```nginx
location / {
    proxy_pass http://127.0.0.1:8090;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_read_timeout 360s;
    client_max_body_size 64m;
}
```

Then change the [settings](Settings.md):

```json
{
  "meta": { "appURL": "https://example.com" },
  "trustedProxy": { "headers": ["X-Forwarded-For"] }
}
```

Without `trustedProxy`, [all visitors share one rate limit](Settings.md#behind-a-proxy). Without `appURL`, the links in emails lead to `localhost`.

To start it with the machine, for example with systemd:

```ini
[Unit]
Description=PyBase
After=network.target

[Service]
User=pybase
WorkingDirectory=/srv/myapp
ExecStart=/srv/myapp/.venv/bin/pybase serve
Restart=always

[Install]
WantedBy=multi-user.target
```

When PyBase stops, it closes the realtime connections and gives other running requests up to 10 seconds to finish. Clients of the JS SDK reconnect on their own once it's back. Then it sends the emails that are still waiting, gives waiting [webhook](Webhooks.md) requests up to 10 seconds, and closes the database.

systemd usually allows 90 seconds for all of this, which is enough unless many emails wait. Docker allows only 10 before it ends the process, so give it more time, for example with `docker stop -t 60` or `stop_grace_period: 60s` in a Compose file.

## Before you open it to others

- [ ] HTTPS works, and port 8090 can't be reached from outside.
- [ ] `trustedProxy` and `appURL` are set.
- [ ] [Rate limits](Settings.md#rate-limits) are on. They are off in installations from before 0.2.4.
- [ ] You have read every rule of every collection. `""` means **everyone**. For rules on lists, see [Filters](Filters.md#lists-each-all-versus-any).
- [ ] The `createRule` of `users` is what you want. By default, anyone can sign up.
- [ ] Fields that nobody should see are `hidden`, and files that aren't public are `protected`.
- [ ] [Views](Views.md) select only what their readers may see.
- [ ] Superusers have long passwords, and two-step login if you can. If you always use the same addresses, [allow only those](Settings.md#superuser-addresses).
- [ ] You have read the [known limits](#known-limits).
- [ ] You have a backup, and have tried to restore it.

## Known limits

- **The last save wins, per field.** A save only writes the fields it changed. If two people change the same field of one record at nearly the same moment, the later save keeps its value.
- **Files** are kept on the server's disk only.
- **One process.** PyBase can't be spread over several servers.
- **Slow connections.** PyBase doesn't close connections that send a request very slowly or never finish it, and doesn't limit how many one address opens. That's the proxy's job. nginx gives up on silent clients after 60 seconds, and [`limit_conn`](https://nginx.org/en/docs/http/ngx_http_limit_conn_module.html) limits the connections of an address. For Caddy, set [`timeouts`](https://caddyserver.com/docs/caddyfile/options#timeouts).

## Backups

Everything is in the data folder: `data.db` with all records and settings, `storage` with the files, and `auxiliary.db` with the [logs](Settings.md#logs). It contains the password hashes and the secrets of your settings, so store backups safely.

The easiest way is a backup [through the API](Backups.md). It works while the server runs, and makes one zip file in `pb_data/backups`. **Copy it to another machine:** a backup on the same disk doesn't survive the disk.

You can also stop the server and copy the folder:

```sh
cp -a pb_data backup-2026-01-31
```

**Don't copy `data.db` while the server runs.** The copy can be broken, because recent changes are in a second file.

To go back to a copied folder, stop the server and put it back in its place. A backup made through the API can be [restored through it](Backups.md#restore-a-backup) too.

## Upgrades

1. Read the [changelog](https://github.com/1sun12/PyBase/blob/main/CHANGELOG.md).
2. Make a backup.
3. `pip install --upgrade --force-reinstall git+https://github.com/1sun12/PyBase`
4. Restart the server.

## When something doesn't work

| What you see | What it usually is |
|---|---|
| 403 `Only superusers can perform this action.` | The collection's rule for this is `null`. |
| 404 for a record that exists | The rule doesn't match for this caller. |
| 400 `Failed to create record` with empty `data` | The `createRule` doesn't match, or a hook raised an error. |
| An empty list | The `listRule` filters everything out. Try it as a superuser. |
| 401 for a token that worked before | It expired, or the password or email changed. |
| 403 `Superusers aren't allowed from this IP address.` | The [list of addresses](Settings.md#superuser-addresses) doesn't have yours. Change it with `pybase superuser ips` on the server. |
| 429 | A rate limit, or [too many large requests at the same time](Settings.md#rate-limits). Behind a proxy, check `trustedProxy`. |
| Realtime events arrive late, in bursts | The proxy buffers them. |
| `expand` is empty | The `viewRule` of the other collection doesn't match. |
