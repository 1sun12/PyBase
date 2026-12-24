# Scheduled jobs

Run a Python function on a schedule, for example every night. Define jobs in the [app file](Python.md#the-app-file):

```python
from pybase import PyBase

app = PyBase()


def cleanup():
    for post in app.records("posts").all("draft = true"):
        app.records("posts").delete(post.id)


app.cron.add("cleanup", "0 3 * * *", cleanup)  # every day at 03:00 UTC
```

- Adding a job with the same id replaces it. `app.cron.remove("cleanup")` removes it.
- A job is a plain function without arguments. `async def` isn't allowed.
- Jobs run only while the server runs, each in its own thread. A time that passes while the server is down isn't made up.
- An error in a job is logged, and the other jobs keep running.
- A job that is still running isn't started a second time. The skipped start is logged.
- Stopping the server starts no new jobs, and waits up to 10 seconds for the running ones. After that, their database queries are interrupted, and the server stops.
- Ids that start with `__pb` are for PyBase's own jobs, and are listed last.

## PyBase's own jobs

| Id | Schedule | What it does |
|---|---|---|
| `__pbLogsCleanup__` | Every 6 hours | Deletes [log entries](Settings.md#logs) older than `logs.maxDays`. After 50,000 deleted entries, it also gives the space back to the disk. |
| `__pbOTPCleanup__` | Every hour | Deletes expired [one-time codes](Auth.md#one-time-codes). |
| `__pbMFACleanup__` | Every hour | Deletes expired [MFA](Auth.md#mfa) sessions. |
| `__pbDBOptimize__` | Every 12 hours | Shortens SQLite's WAL files, and refreshes its statistics so that queries stay fast. |
| `__pbWebhooks__` | Every minute | Sends failed [webhook](Webhooks.md#slow-and-failing-receivers) requests again when they're due, and deletes deliveries older than 7 days. |
| `__pbAutoBackup__` | `backups.cron` | Makes a [scheduled backup](Backups.md#make-backups-on-a-schedule). Only there while `backups.cron` is set. |

To change one, add a job with the same id in your app file. To switch one off, use `app.cron.remove("__pbLogsCleanup__")`. `__pbAutoBackup__` is different: it always follows `backups.cron`, so change that setting instead.

## Schedules

Five parts separated by single spaces, in UTC:

| Part | Values |
|---|---|
| minute | 0-59 |
| hour | 0-23 |
| day of the month | 1-31 |
| month | 1-12 |
| day of the week | 0-6, 0 is Sunday |

Each part takes `*`, a number, a range (`1-5`), a list (`1,15`) or a step (`*/10`, `8-18/2`). A job runs when **all five** parts match: `0 0 13 * 5` is only a Friday the 13th.

These names work too: `@yearly` (or `@annually`), `@monthly`, `@weekly`, `@daily` (or `@midnight`) and `@hourly`. An invalid expression raises an error in `app.cron.add`.

## List the jobs

`GET /api/crons`, superusers only:

```bash
curl -s http://127.0.0.1:8090/api/crons -H "Authorization: $TOKEN"
```

```json
[{"id":"cleanup","expression":"0 3 * * *"},{"id":"__pbDBOptimize__","expression":"0 */12 * * *"}]
```

## Run a job now

`POST /api/crons/{id}`, superusers only, answers 204 and runs the job in the background:

```bash
curl -s -X POST http://127.0.0.1:8090/api/crons/cleanup -H "Authorization: $TOKEN"
```

An unknown id is a 404.
