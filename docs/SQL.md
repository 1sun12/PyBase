# SQL

Superusers can run an SQL statement on the records, for example to count something or to correct many records at once. Guests get 401, and other accounts get 403, as do superusers from an address that [`superuserIPs`](Settings.md#superuser-addresses) leaves out.

**Make a [backup](Backups.md) before you change something with SQL.** PyBase checks nothing about the new values, and there is no undo.

## Run a query

```http
POST /api/sql
```

```sh
curl -X POST http://127.0.0.1:8090/api/sql \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "SELECT title, rank FROM posts ORDER BY rank DESC LIMIT 2"}'
```

```json
{
  "execTime": 1.284,
  "affectedRows": 0,
  "columns": [
    { "name": "title", "type": "TEXT", "nullable": true },
    { "name": "rank", "type": "NUMERIC", "nullable": true }
  ],
  "rows": [["two", "2"], ["one", "1.5"]],
  "truncated": false
}
```

| Key | Meaning |
|---|---|
| `execTime` | Milliseconds. |
| `affectedRows` | How many rows an `INSERT`, `UPDATE` or `DELETE` changed. |
| `columns` | `type` is the type in the database. It's empty for an expression and after `RETURNING`. `nullable` is always `true`. |
| `rows` | Every value is a text or `null`. |
| `truncated` | `true` if there were more rows than the answer may hold. |

A query that fails or isn't allowed returns 400 with the reason, for example `Failed to run the query: no such column: titel.`

The JS SDK has `pb.sql.run(query)` for it. Never put text from a user into a query.

## What is allowed

One statement per request, with at most 5,000 characters:

- **`SELECT`** reads every collection and view. Passwords and `tokenKey` are always `null`, also inside conditions and subqueries. They can't be used in `USING`, and their collections can't be used in a `NATURAL JOIN`.
- **`INSERT`, `UPDATE` and `DELETE`** work on the records of your collections, but not of system collections such as `_superusers`, or views.
  - Passwords and `tokenKey` can't be changed. Such a statement can't read them either, so write `RETURNING id` instead of `RETURNING *` for an auth collection.
  - Rows can't be added to collections with a password field, which includes all auth collections. [Create accounts](Records.md#create-a-record) through the API.

Everything else is refused, for example `CREATE`, `ALTER`, `DROP`, `ATTACH`, `PRAGMA`, `VACUUM` and transactions. Change tables through the [collections API](Collections.md), or PyBase won't know about it. PyBase's own tables, such as the settings and the codes for logins, can't be read or changed.

## What doesn't happen

SQL goes straight to the database. For an `INSERT`, `UPDATE` or `DELETE`:

- **No checks:** API rules, required fields, limits and other validation don't apply. `created` and `updated` aren't set, and a new record without an `id` gets a random one.
- **No reactions:** [hooks](Python.md#hooks) don't run, and [realtime](Realtime.md) subscribers and [webhooks](Webhooks.md) aren't told.
- **No cleaning up:** the files of deleted records stay on the disk, records that point to a deleted one keep its id, and `cascadeDelete` does nothing.
- **Accounts stay logged in:** changing an email with SQL doesn't end the logins of the account, as the API would.

To have all of this, use the [records API](Records.md) or [Python](Python.md#records).

## Limits

| What | Limit |
|---|---|
| A `SELECT` | 30 seconds. Others can save meanwhile |
| A change | 10 seconds, then it's rolled back. **Nobody else can save meanwhile** |
| The answer | 1,000 rows and 10 MB. The rest is left out, and `truncated` is `true` |
| A single value | 2 MB, also while the query works with it |
| Columns | 200, or more if a collection has more |

The time is checked between the steps of a query. A single function call on very large texts, such as `instr()`, can take longer.

Every query is written to the [logs](Settings.md#logs) with the id of the superuser. That includes its text, so don't write secrets into a query.

## Differences from the reference server

The answer has the same shape, plus `truncated`. The limits are stricter on purpose, so that a stolen superuser token can't be used to forge logins that keep working later: passwords, `tokenKey` and the server's own tables stay hidden, system collections can't be changed, and only the four statements above run.
