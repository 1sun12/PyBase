# Overview

## Base URL

`pybase serve` listens on `http://127.0.0.1:8090` by default (change it with `--http host:port`). Every API path starts with `/api/`.

## Authentication

Send the token from a login response in the `Authorization` header. A `Bearer ` prefix is optional:

```http
Authorization: eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...
```

- Without a token, the request runs as a **guest**. An unknown or expired token gets 401 on every `/api/` endpoint, so a client notices at once that its login ended (for example after a password change on another device).
- Tokens come from [Auth](Auth.md). They stop working when the record's password or email changes.
- **Superusers** are the records of the `_superusers` collection. They can call every endpoint and bypass every API rule.

## Request bodies

Requests with a body accept:

- `application/json`;
- `multipart/form-data` and `application/x-www-form-urlencoded`. Plain values are converted: `"true"` and `"false"` become booleans, and a numeric string becomes a number only when nothing is lost (`"12"` becomes `12`, but `"007"`, `"1.50"` and `"1e5"` stay strings). A repeated key becomes a list. Any part named `@jsonPayload` is parsed as a JSON object and merged over the other fields, so it can carry objects, arrays and `null`.

Files are sent as multipart parts; see [Files](Files.md).

JSON that can't be represented safely is refused with 400: `NaN`, `Infinity`, broken Unicode, or extreme nesting.

The body size limit is 32 MiB, and larger bodies get 413. For the record routes, the limit grows by what the collection's file fields allow. [Batch](Batch.md) requests have their own limit.

## Responses

Successful responses are JSON with status `200`. Deletes, truncates and realtime subscription requests return `204` with no body. Unknown query parameters are ignored.

### Errors

Every error has the same shape. `data` is always an object. For validation errors, it maps each failing field to a code and message:

```json
{
  "status": 400,
  "message": "Failed to create collection.",
  "data": {
    "name": { "code": "validation_required", "message": "Cannot be blank." }
  }
}
```

| Status | Meaning |
|---|---|
| 400 | The request or its data is invalid. Unexpected server-side errors also return 400 with a generic message. |
| 401 | A valid auth token is required. |
| 403 | The caller isn't allowed to do this (for example, a `null` API rule and a non-superuser). |
| 404 | The resource doesn't exist, or the caller's API rule hides it. |
| 413 | The request body is too large. |
| 429 | Too many requests. See [rate limits](Settings.md#rate-limits). |
| 500 | An internal error the server couldn't recover from. |

## API rules

Each collection has five rules that control its record endpoints: `listRule`, `viewRule`, `createRule`, `updateRule` and `deleteRule`.

| Rule value | Who may perform the operation |
|---|---|
| `null` | Only superusers. Everyone else gets 403. |
| `""` (empty string) | Everyone, including guests. |
| A filter, e.g. `"owner = @request.auth.id"` | Callers for whom the filter matches the record. |

When a filter rule doesn't match:

- **list**: the record is left out of the results;
- **view, update, delete**: 404, as if the record didn't exist;
- **create**: 400 `Failed to create record`.

Rules use the [filter syntax](Filters.md), including `@request.auth.*` for the logged-in record. Superusers bypass all rules.

A write is checked twice: when the request comes in, after which your [hooks](Python.md) run, and again right before it's saved, while nobody else can write. So several requests at the same moment can't get past a rule such as `stock > 0`. The second check sees what your hooks have saved in the meantime. It may take at most 3 seconds, or the write is refused like one that the rule forbids.

## Record shape

Every record has `id` (15 lowercase letters and digits), `collectionId` and `collectionName`, plus its fields. Timestamps are not automatic: add `autodate` fields named `created` and `updated` to a collection to get them ([example](Collections.md#create-a-collection)). The built-in `users` and `_superusers` collections have both. Dates are UTC strings in the format `2026-01-31 13:45:00.000Z`.

Fields marked `hidden` are only returned to superusers. In auth collections, `password` and `tokenKey` are never returned, and `email` is only returned to the record's owner, to superusers, or when the record's `emailVisibility` is `true`. In a client's `filter` and `sort`, an email whose `emailVisibility` is `false` counts as empty, except for superusers.

## Health check

```http
GET /api/health
```

```json
{ "message": "API is healthy.", "code": 200, "data": {} }
```

For a superuser, `data` also tells how the server sees the request:

```json
{ "message": "API is healthy.", "code": 200, "data": { "canBackup": true, "realIP": "203.0.113.9", "possibleProxyHeader": "X-Forwarded-For" } }
```

| Key | Meaning |
|---|---|
| `canBackup` | `false` while a [backup](Backups.md) is being made or restored, so that another one would be refused. |
| `realIP` | The address that PyBase takes for the caller. If this is your proxy's address, set [`trustedProxy`](Settings.md#behind-a-proxy). |
| `possibleProxyHeader` | The first header with a value out of `trustedProxy.headers`, `CF-Connecting-IP`, `Fly-Client-IP` and `X-Forwarded-For`, or empty. A header here doesn't mean that PyBase trusts it. |
