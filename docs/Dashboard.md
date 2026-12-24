# Dashboard

`pybase serve` also serves a dashboard at `/_/`, by default `http://127.0.0.1:8090/_/`. It's for superusers only, and uses the same [API](README.md) as everyone else. The top of each page shows the main request behind it.

The dashboard is dark only for now.

## Log in

Use the email and password of a superuser. `pybase superuser upsert EMAIL PASSWORD` creates one.

- If [two-step login](Auth.md#superusers) is on, a code from your email comes next. If the email doesn't arrive, run `pybase superuser otp EMAIL` on the server, and enter the code and its ID under "No email?".
- The login belongs to the browser tab. It ends when you close the tab, and is renewed while you use the dashboard.

## Records

![The records of a collection in a table, with a filter above it](images/dashboard-records.png)

Choose a collection on the left to see its records. Click a column's name to sort. The filter uses the same [language](Filters.md) as the API. Both are part of the address, so you can bookmark them. Tick records to delete them.

"New record", or the id of a record, opens the form:

![The form of a record. One changed field is marked, and the side shows what will be sent](images/dashboard-record.png)

- Only the fields you changed are sent. The side shows the request before you save.
- Dates are in the time zone of your browser, and are stored in UTC.
- Leaving with unsaved changes asks first.
- The records of a [view](Views.md) are read-only.

## Collections

"New collection" creates one, and "Fields and indexes" above the records changes it:

![The form of a collection with its fields](images/dashboard-collection.png)

- Here are the [fields](Collections.md), [API rules](Overview.md#api-rules), indexes and, for accounts, the login options.
- The side lists what a save changes. If data would be lost, saving asks first.
- Opening a rule of an existing collection to everyone asks first, too.
- For a view, "Try the query" shows its fields and some records without saving.

"Empty" deletes all records of a collection, and "Delete" the collection too. Only a backup can bring them back.

## Logs

![The logs with a bar for every hour](images/dashboard-logs.png)

The requests and problems of the last days, with a [filter](Logs.md). Choose a bar to see only that hour.

## The other pages

| Page | What it does |
|---|---|
| SQL | Runs one [SQL statement](SQL.md). It can change data, and there is no undo. |
| Webhooks | Adds and tests addresses that are [told about changes](Webhooks.md). |
| Backups | Makes, downloads, uploads and restores [backups](Backups.md), and sets their schedule. |
| Jobs | Lists the [scheduled jobs](Jobs.md) and starts one right away. |
| Settings | Email, rate limits, superuser addresses, the proxy and [more](Settings.md). |
