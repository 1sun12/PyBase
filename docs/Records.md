# Records

Record endpoints live under `/api/collections/{collection}/records`. Each operation is controlled by the collection's [API rules](Overview.md#api-rules).

## List records

```http
GET /api/collections/{collection}/records
```

| Query parameter | Default | Description |
|---|---|---|
| `page` | `1` | The page to return. |
| `perPage` | `30` | Records per page. The maximum is 1000; larger values are lowered to 1000, and the value used is returned. |
| `sort` | none | Comma-separated fields; prefix `-` for descending. `@random` and `@rowid` are also accepted. Example: `-created,title`. |
| `filter` | none | A [filter expression](Filters.md), e.g. `status = "active" && created > "2026-01-01"`. At most 3500 characters. |
| `skipTotal` | `false` | `1` or `true` skips counting. `totalItems` and `totalPages` are then `-1`, which makes large lists faster. |
| `expand` | none | Relations to load. See [Expand](#expand). |
| `fields` | all | Fields to return. See [Fields](#fields). |

```json
{
  "page": 1,
  "perPage": 30,
  "totalItems": 2,
  "totalPages": 1,
  "items": [
    { "id": "ra0f8kqh2m1x9vb", "collectionId": "pbc_1125843985", "collectionName": "posts", "title": "Hello", "created": "...", "updated": "..." }
  ]
}
```

- `listRule` is `null` and you aren't a superuser: 403.
- Records the `listRule` doesn't match are left out.
- Only superusers may use `@collection.*` or `@request.*` in `filter` or `sort` (others get 403).
- An invalid filter or sort returns 400, and so does a query that takes longer than 30 seconds.

## View a record

```http
GET /api/collections/{collection}/records/{id}
```

Returns the record. Query parameters: `expand`, `fields`. 404 if it doesn't exist or `viewRule` doesn't match; 403 if `viewRule` is `null` and you aren't a superuser.

## Create a record

```http
POST /api/collections/{collection}/records
```

The body holds the field values (JSON, multipart or urlencoded; see [Request bodies](Overview.md#request-bodies)). To upload files, see [Files](Files.md#upload). An `id` may be supplied (15 characters, `a-z0-9`); otherwise one is generated. Query parameters: `expand`, `fields`.

```sh
curl -X POST http://127.0.0.1:8090/api/collections/posts/records \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"title": "Hello", "author": "ra0f8kqh2m1x9vb"}'
```

Returns the created record. Errors:

- 403 if `createRule` is `null` and you aren't a superuser;
- 400 `Failed to create record` if `createRule` doesn't match, or takes longer than 30 seconds to check;
- 400 with field errors in `data` if validation fails.

**Auth collections** also need `password` and `passwordConfirm`. Non-superusers can't set `verified`, and hidden fields are ignored for them.

## Update a record

```http
PATCH /api/collections/{collection}/records/{id}
```

Send only the fields to change. Query parameters: `expand`, `fields`. Returns the updated record. 404 if it doesn't exist or `updateRule` doesn't match; 403 if `updateRule` is `null` and you aren't a superuser; 400 on validation errors.

To change the password of an auth record, send `password`, `passwordConfirm` and `oldPassword`. Superusers and records allowed by the collection's `manageRule` don't need `oldPassword`.

### Modifiers

Number, select, relation and file fields accept modifiers in the key, so you can change a value without reading it first. Simultaneous changes to one record don't lose a step: `{"views+": 1}` from many clients at once adds them all.

| Key | Effect | Example |
|---|---|---|
| `field+` | Add to a number, or append to a list | `{"views+": 1}`, `{"tags+": "new"}` |
| `+field` | Prepend to a list | `{"+tags": "first"}` |
| `field-` | Subtract from a number, or remove from a list | `{"tags-": ["old"]}` |

Modifiers work on create too, and in multipart bodies.

## Delete a record

```http
DELETE /api/collections/{collection}/records/{id}
```

Returns 204. 404 if it doesn't exist or `deleteRule` doesn't match; 403 if `deleteRule` is `null` and you aren't a superuser.

Relations pointing at the deleted record are updated: with `cascadeDelete`, the referencing record is deleted too; otherwise the id is removed from it. If that would leave a **required** relation empty, the delete fails with 400.

## Expand

`expand` loads related records into an `expand` object on each record, in the same request.

```http
GET /api/collections/comments/records?expand=post.author,user
```

```json
{
  "id": "c1a2b3c4d5e6f7g",
  "post": "p1a2b3c4d5e6f7g",
  "user": "u1a2b3c4d5e6f7g",
  "expand": {
    "post": {
      "id": "p1a2b3c4d5e6f7g",
      "title": "Hello",
      "author": "a1a2b3c4d5e6f7g",
      "expand": { "author": { "id": "a1a2b3c4d5e6f7g", "name": "Ann" } }
    },
    "user": { "id": "u1a2b3c4d5e6f7g", "name": "Bob" }
  }
}
```

- Separate paths with commas, and nest with dots, up to 6 levels.
- A single relation expands to an object; a multiple relation (`maxSelect > 1`) expands to a list.
- **Back relations:** `{collection}_via_{field}` expands the records of another collection that point at this one, e.g. `comments_via_post` on a post. The result is a list, unless that field has a unique index. At most 1000 records are loaded.
- Each related record must pass its own collection's `viewRule`. Records that don't are left out. If the related collection's `viewRule` is `null`, only superusers get them.
- A `hidden` relation field, or a back relation through one, is only expanded for superusers. For anyone else it looks empty, because the result would show that two records are linked.
- Unknown or failing paths are skipped silently. They never fail the request.
- All lookups of one request share a limit of 30 seconds. Paths that aren't loaded by then are left out, and the log says so. If a collection is large, an index on its relation field makes back relations fast.
- If a record has nothing that you may see behind a path, its `expand` is `{}`. The answer doesn't say whether something is hidden. If every path is unknown, there is no `expand` key.

## Fields

`fields` limits which keys the response contains. It applies to records in lists (inside `items`), single records and auth responses.

```http
GET /api/collections/posts/records?fields=id,title,expand.author.name
```

- Separate keys with commas. Use dots for nested keys, such as `expand.author.name`.
- `*` selects every key at its level.
- `field:excerpt(maxLength, withEllipsis?)` returns a plain-text excerpt of a text or HTML field, e.g. `body:excerpt(200,true)`.
