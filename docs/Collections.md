# Collections

A collection is a table: a name, a list of fields, indexes and [API rules](Overview.md#api-rules). Collections are created and changed at runtime through these endpoints. **All collection endpoints require a superuser token**: guests get 401, and other records get 403.

## Collection types

| Type | Purpose |
|---|---|
| `base` | Plain records. |
| `auth` | Records that can log in. Adds `email`, `emailVisibility`, `verified`, `password` and `tokenKey` fields, and the [auth options](#auth-options). |
| `view` | Read-only records from an SQL query. See [Views](Views.md). |

Two collections exist from the start: `_superusers` (id `pbc_3142635823`) and `users` (id `_pb_users_auth_`). Four more belong to the login features: `_authOrigins`, `_externalAuths`, `_mfas` and `_otps`.

## The collection object

```json
{
  "id": "pbc_1125843985",
  "name": "posts",
  "type": "base",
  "system": false,
  "fields": [
    { "id": "text3208210256", "name": "id", "type": "text", "system": true, "primaryKey": true, "required": true,
      "autogeneratePattern": "[a-z0-9]{15}", "min": 15, "max": 15, "pattern": "^[a-z0-9]+$", "hidden": false, "presentable": false, "help": "" },
    { "id": "text724990059", "name": "title", "type": "text", "required": true, "min": 0, "max": 0, "pattern": "",
      "autogeneratePattern": "", "primaryKey": false, "system": false, "hidden": false, "presentable": false, "help": "" }
  ],
  "indexes": [],
  "listRule": "",
  "viewRule": "",
  "createRule": null,
  "updateRule": null,
  "deleteRule": null,
  "created": "2026-01-31 13:45:00.000Z",
  "updated": "2026-01-31 13:45:00.000Z"
}
```

- `id` is generated from the type and name when omitted.
- `indexes` holds raw `CREATE INDEX` statements, for example ``"CREATE UNIQUE INDEX `idx_slug` ON `posts` (`slug`)"``.
- Field ids are generated from the type and name. Keep a field's `id` when renaming it, so its data is kept.

## Fields

Every field has `name`, `type`, and the common options `id`, `system`, `hidden`, `presentable`, `required` and `help`. A field name can't be one of `id` (taken), `collectionId`, `collectionName`, `expand`, `null`, `true`, `false` or `_rowid_`. An option of the wrong type, such as `"cascadeDelete": "false"` as text, returns 400. `null` means the default.

| Type | Stored value | Options |
|---|---|---|
| `text` | string | `min`, `max` (characters, default max 5000), `pattern` (regex, without lookarounds, backreferences, atomic groups or possessive repeats, and of limited size, so that a check is never slow; a new or changed value of a field with a pattern may have at most 255 characters), `autogeneratePattern` (only character classes such as `[a-z0-9]`, `\d` and `\w`, each with an optional count such as `{8}`, and plain characters), `primaryKey` |
| `number` | number | `min`, `max`, `onlyInt` |
| `bool` | boolean | none (`required` means it must be `true`) |
| `email` | string | `onlyDomains`, `exceptDomains` |
| `url` | string, `scheme://...`. `javascript://` addresses and addresses with a backslash are refused. | `onlyDomains`, `exceptDomains` (compared with the domain that a browser opens, without user name and port) |
| `editor` | string (HTML) | `maxSize` (bytes), `convertURLs` |
| `date` | string, `YYYY-MM-DD HH:MM:SS.sssZ` | `min`, `max` |
| `autodate` | date string set by the server | `onCreate`, `onUpdate` |
| `select` | string, or list when `maxSelect > 1` | `values` (allowed values), `maxSelect` |
| `json` | any JSON | `maxSize` (bytes) |
| `relation` | record id, or list of ids when `maxSelect > 1` | `collectionId`, `minSelect`, `maxSelect`, `cascadeDelete` |
| `file` | file name, or list | `maxSelect`, `maxSize`, `mimeTypes`, `thumbs`, `protected`. See [Files](Files.md). |
| `password` | write-only, stored as a bcrypt hash | `min`, `max`, `pattern`, `cost` |
| `geoPoint` | `{"lon": 0, "lat": 0}` | none |

## Auth options

`auth` collections have these extra top-level keys:

| Key | Meaning |
|---|---|
| `authRule` | A filter the record must match to log in. `""` allows every record; `null` blocks everyone but superusers. Changing it logs out all records of the collection. |
| `manageRule` | A filter that lets other records manage this one (change its email, password or `verified` without the old password). `null` disables it. |
| `passwordAuth` | `{"enabled": true, "identityFields": ["email"]}`. Each identity field needs a unique index, and at least one is required while password login is on. |
| `authToken` | `{"duration": 432000, "secret": "..."}` (seconds; 432000 is 5 days). The duration must be 10 to 94670856 seconds, and the secret 30 to 255 characters. Changing `secret` logs out every record of the collection. |
| `fileToken` | The same two keys, for the tokens of [protected files](Files.md#protected-files) (180 seconds by default). |
| `verificationToken`, `passwordResetToken`, `emailChangeToken` | The same two keys, for the links in [emails](Email.md) (1 day, 30 minutes and 30 minutes by default). |
| `verificationTemplate`, `resetPasswordTemplate`, `confirmEmailChangeTemplate` | `{"subject": "...", "body": "..."}`. See [email templates](Email.md#templates). |
| `authAlert` | `{"enabled": true, "emailTemplate": {...}}`. Emails the owner about [logins from new devices](Email.md#login-alerts). |
| `otp` | `{"enabled": false, "duration": 180, "length": 8, "emailTemplate": {...}}`. [One-time codes](Auth.md#one-time-codes). |
| `mfa` | `{"enabled": false, "duration": 600, "rule": ""}`. [Two-step login](Auth.md#mfa). |
| `oauth2` | `{"enabled": false, "providers": [], "mappedFields": {...}}`. [OAuth2 login](OAuth2.md). |

The `_superusers` collection is protected so that its records can always log in: its rules can't be changed, password login stays on, and OAuth2 stays off.

## List collections

```http
GET /api/collections
```

Query parameters: `page`, `perPage`, `sort`, `filter` and `skipTotal`, as for [records](Records.md#list-records). Filters and sorting can use `id`, `name`, `type`, `system`, `created` and `updated`.

```json
{ "page": 1, "perPage": 30, "totalItems": 7, "totalPages": 1, "items": [ { "id": "...", "name": "posts", "...": "..." } ] }
```

## Scaffolds

```http
GET /api/collections/meta/scaffolds
```

Returns a blank collection object for each type (`base`, `auth`, `view`), with the default fields and options already filled in.

## View a collection

```http
GET /api/collections/{collection}
```

Returns the collection object, or 404.

## Create a collection

```http
POST /api/collections
```

The body is a collection object. Only `name` is required, and `type` defaults to `base`. Default fields (like `id`, and the auth fields) are added for you. `created` and `updated` timestamps are **not** added automatically; include them as `autodate` fields, as below, if you want them.

```sh
curl -X POST http://127.0.0.1:8090/api/collections \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "name": "posts",
    "listRule": "",
    "viewRule": "",
    "createRule": "@request.auth.id != \"\"",
    "fields": [
      { "name": "title", "type": "text", "required": true },
      { "name": "author", "type": "relation", "collectionId": "_pb_users_auth_" },
      { "name": "created", "type": "autodate", "onCreate": true },
      { "name": "updated", "type": "autodate", "onCreate": true, "onUpdate": true }
    ]
  }'
```

Returns the created collection. Validation errors return 400 `Failed to create collection.` with details in `data`.

## Update a collection

```http
PATCH /api/collections/{collection}
```

Send only the keys to change. `fields`, when sent, is the **complete** new list: fields left out are dropped together with their data. Changing a field's type isn't allowed, and system fields can't be removed or renamed. A collection's `id` can't change, and `created` and `updated` are set by the server.

Returns the updated collection. Validation errors return 400 `Failed to update collection.`

## Delete a collection

```http
DELETE /api/collections/{collection}
```

Deletes the collection and all its records. Returns 204. System collections, collections that others reference through a relation field, and collections that a [view](Views.md) uses, can't be deleted (400).

## Truncate a collection

```http
DELETE /api/collections/{collection}/truncate
```

Deletes every record but keeps the collection. Deletes run one by one, so relation cascades apply. Returns 204.

## Import collections

```http
PUT /api/collections/import
```

```json
{ "collections": [ { "name": "posts", "fields": [ { "name": "title", "type": "text" } ] } ], "deleteMissing": false }
```

Creates and updates many collections in one step, for example to copy the structure of one server to another. The items are collection objects, as `GET /api/collections` returns them. Records aren't copied.

- A collection is matched by `id`, or by `name` if it has no `id`. Keys that you don't send stay as they are.
- Collections can refer to each other, in any order.
- A view that was already broken and isn't in the import is skipped and logged.
- Either everything is imported, or nothing is. A problem returns 400 `Failed to import collections.`, with the reason in `data.collections`.
- A field with the same name and type as a stored one keeps its data, even if its id differs.

**With `"deleteMissing": true`, everything that isn't in the list is deleted:** other collections with all their records and files, and the missing fields of the listed collections with their data. Only system collections and system fields are kept. There is no undo, so back up `pb_data` first.

Returns 204.
