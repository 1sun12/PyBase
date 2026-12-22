# Views

A collection of type `view` shows the result of an SQL query. Its records are read through the normal [record](Records.md) endpoints, with API rules, filters, sorting, `expand` and `fields`. They can't be created, changed or deleted, and there are no realtime events for them.

Use a view for totals, for data from several collections, or to show only some fields of a collection.

## Create a view

Superusers create it like any other collection, with a `viewQuery`:

```sh
curl -X POST http://127.0.0.1:8090/api/collections \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "name": "post_stats",
    "type": "view",
    "listRule": "",
    "viewRule": "",
    "viewQuery": "SELECT posts.id, posts.title, count(comments.id) AS total FROM posts LEFT JOIN comments ON comments.post = posts.id GROUP BY posts.id"
  }'
```

```sh
curl "http://127.0.0.1:8090/api/collections/post_stats/records?filter=total>3&sort=-total"
```

A view has a `listRule` and a `viewRule`. The other three rules must be `null`, and it has no indexes.

**The query can read every table, and the rules of those collections don't apply to it.** Whoever may read the view sees everything that it selects, for example an email address, whatever its `emailVisibility`. A query that reads a password field, the `tokenKey` of an auth collection, the settings (`_params`), the collection definitions (`_collections`), the tables `_otps`, `_mfas`, `_authOrigins` and `_externalAuths`, SQLite's own tables such as `sqlite_master` and `dbstat`, or a pragma function such as `pragma_database_list` is refused with 400. So is a `USING` with one of these columns, and a `NATURAL` join in a query that uses an auth collection or another one with a password field. The reference server allows it.

Versions before 0.2.7 didn't check this. When the server starts, a stored view that reads any of these gets `null` as its `listRule` and `viewRule`, so only superusers can read it. The log names the view and its old rules. Change its `viewQuery`, then set the rules again.

## The query

- One `SELECT` statement in SQLite's dialect. The table names are the collection names.
- It must have an `id` column, with a different value in every row. If there is none, use `(ROW_NUMBER() OVER()) AS id`. An id that isn't text is converted.
- `*` isn't allowed. Name the columns.
- Put expressions in parentheses and give them a name: `(price * 2) AS double`.
- Column names may only have letters, digits and `_`.

## Fields

The fields are worked out from the query, so `fields` in the request is ignored.

| Column | Field |
|---|---|
| A field of a collection | The same type and options, under the column's name. A file field works for downloads, too. |
| The `id` of a collection, under another name | A `relation` to that collection, so it can be expanded |
| `count(...)`, `total(...)` | `number` |
| `CAST(... AS INT)`, `REAL`, `TEXT`, `BOOL` and the like | `number`, `text` or `bool` |
| Anything else | `json`, which can hold any value |

If a collection changes, the views that use it are updated. A field that a view uses can't be removed or renamed, and a collection that a view uses can't be deleted: the request returns 400 and names the view. Change or delete the view first, or send both changes together in an [import](Collections.md#import-collections).

## Try a query

```http
POST /api/collections/meta/dry-run-view
```

```json
{ "query": "SELECT id, title FROM posts" }
```

Superusers only. Returns the `fields` and up to 10 records in `sample`, without saving anything. A query that doesn't work returns 400 with the reason. It must finish within 10 seconds.

Saving a view tries out its query in the same way. In an [import](Collections.md#import-collections), a new query that uses a collection from the same import has only 1 second, because other saves have to wait for it.
