# Logs

PyBase stores requests and the messages of your app in a [log database](Settings.md#logs). These endpoints read and clear them.

**All of them require a superuser token**: guests get 401, and other records get 403. Successful requests to them aren't stored, so that reading the logs doesn't fill them. Failed ones are.

Entries are written in groups, so a new one can take up to 3 seconds to appear.

## List the logs

```http
GET /api/logs
```

```sh
curl -G http://127.0.0.1:8090/api/logs -H "Authorization: $TOKEN" \
  --data-urlencode 'filter=data.status >= 400 && created > "2026-01-01 00:00:00.000Z"' \
  --data-urlencode 'sort=-created' --data-urlencode 'perPage=20'
```

```json
{
  "page": 1,
  "perPage": 20,
  "totalItems": 1,
  "totalPages": 1,
  "items": [
    {
      "id": "k3v9x0q2m7c1b8z",
      "created": "2026-01-31 12:00:00.123Z",
      "level": 8,
      "message": "GET /api/nope",
      "data": { "type": "request", "method": "GET", "status": 404, "url": "/api/nope" }
    }
  ]
}
```

The query parameters `page`, `perPage`, `sort`, `filter` and `skipTotal` work as for [records](Records.md#list-records). Filters and sorting can use `id`, `created`, `level`, `message`, `data`, and any key of `data` with a dot, such as `data.status` or `data.auth`. An invalid filter or sort returns 400. The [levels and the keys of `data`](Settings.md#logs) are described in the settings.

## Count the logs

```http
GET /api/logs/stats
```

The number of entries per hour, oldest first. `filter` works as in the list.

```sh
curl -G http://127.0.0.1:8090/api/logs/stats -H "Authorization: $TOKEN" --data-urlencode 'filter=level >= 4'
```

```json
[{ "total": 12, "date": "2026-01-31 11:00:00.000Z" }, { "total": 3, "date": "2026-01-31 12:00:00.000Z" }]
```

An invalid filter returns 400 `Invalid filter format.`

## View an entry

```http
GET /api/logs/{id}
```

Returns one entry, as in the list, or 404.

## Clear the logs

```http
DELETE /api/logs
```

Deletes every entry, also those not written yet, and gives the space back to the disk. While that runs, other requests can go on, but new log entries wait. Answers 204.

**There is no undo.** So that it doesn't go unnoticed, the first new entry is a warning, `the logs were cleared`, with the id of the superuser in `data.authId`. With `logs.minLevel` above `4` it isn't stored.
