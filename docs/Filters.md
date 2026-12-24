# Filters

The same expression language is used by the `filter` query parameter, by [API rules](Overview.md#api-rules), and by [realtime](Realtime.md) subscription options.

```
status = "active" && (views > 100 || author.verified = true)
```

## Operands

| Operand | Example |
|---|---|
| Field of the collection | `title`, `views`, `created` |
| Field of a related record (dot path through relation fields) | `author.name`, `post.author.verified` |
| Back relation | `comments_via_post.body` |
| String, in single or double quotes | `"hello"`, `'it\'s'` |
| Number | `42`, `-1.5` |
| `true`, `false`, `null` | `deleted = false` |
| Date literal (as a string) | `created >= "2026-01-01 00:00:00.000Z"` |
| Request data (see below) | `@request.auth.id` |
| Date macro (see below) | `@now` |

JSON fields can be read with dot paths too, e.g. `meta.color = "red"`.

## Operators

| Operator | Meaning |
|---|---|
| `=` `!=` | Equal, not equal. `null` and `""` are treated as equal. |
| `>` `>=` `<` `<=` | Comparison (numbers, dates, strings). |
| `~` `!~` | Contains, doesn't contain (case-insensitive `LIKE`). The value is wrapped in `%` unless it already contains `%`. |
| `?=` `?!=` `?>` `?>=` `?<` `?<=` `?~` `?!~` | "Any" versions, for fields that hold several values. |
| `&&` `\|\|` `( )` | And, or, grouping. |
| `// comment` | A comment until the end of the line. |

A bracket can only hold whole comparisons, and needs `&&` or `||` before it. `a = (b = 1)` and `a = 1 (b = 2)` are errors. The reference server accepts them, but ignores the `a =` in the first one. Versions before 0.3.1 did too: a rule that was saved like that now lets nobody in but superusers, and the log names it at every start.

### Lists: `:each`, all versus any

A select, relation or file field with several values is a **list**. To compare its items, add `:each`, or follow the relation to one of its fields:

```
tags:each ?= "news"       // at least one tag is "news"
tags:each = "news"        // every tag is "news"
members.id ?= "abc123"    // at least one related record has this id
members.name = "Ann"      // every related record is called Ann
```

The plain operators require **every** item to match, and the `?` operators require **at least one**. The same goes for back relations, such as `comments_via_post.approved = true`.

**Without `:each`, the whole list is compared, not its items.** So `tags = "news"` and `tags ?= "news"` never match, and `tags != "news"` matches every record. Take care with this in API rules. The exception is `tags ~ "news"`, which searches the text of the whole list.

## Modifiers

| Modifier | Meaning | Example |
|---|---|---|
| `:isset` | The key was sent in the request (only for `@request.*`) | `@request.body.role:isset = false` |
| `:changed` | The value sent differs from the stored one (only for `@request.body.*`) | `@request.body.role:changed = false` |
| `:length` | Number of items in a multi-value field | `tags:length > 2` |
| `:each` | Apply the condition to each item of a multi-value field | `tags:each ~ "a"` |
| `:lower` | Compare lowercased | `title:lower = "hello"` |

## Request data in rules

| Identifier | Value |
|---|---|
| `@request.auth.*` | The logged-in record, e.g. `@request.auth.id`, `@request.auth.collectionName`, `@request.auth.verified`. Empty for guests: `@request.auth.id != ""` means "logged in". |
| `@request.body.*` | A value from the submitted body (create, update and login). An uploaded file has `name`, `originalName` and `size`, e.g. `@request.body.avatar.size < 100000`. |
| `@request.query.*` | A query parameter. If it's sent more than once, the first value counts, here and everywhere else. |
| `@request.headers.*` | A request header, name lowercased with `-` replaced by `_`, e.g. `@request.headers.x_token`. If it's sent more than once, the first value counts. |
| `@request.method` | `GET`, `POST`, ... |
| `@request.context` | `default` for normal requests, `realtime` for realtime events, `expand` while loading expanded records, `password`, `otp` or `oauth2` in the `authRule` of that kind of login, `oauth2` in the `createRule` of an OAuth2 sign-up, `batch` inside a batch, `protectedFile` when a protected file is downloaded. |
| `@collection.{name}.*` | A field of **any** record in another collection, e.g. `@collection.members.user ?= @request.auth.id`. Add `:alias` to join the same collection twice. |

In a client's `filter` or `sort`, `@request.*` and `@collection.*` are for superusers only.

Only superusers can filter or sort by a `hidden` field or a `password` field. For anyone else that returns 400.

## Relations in a client's filter

A client's `filter` and `sort` only see the related records that the `listRule` of their collection shows to that client. A hidden one counts as if it didn't exist: its fields are empty, and it isn't one of the items that a plain operator checks. The record that points at it stays in the list. If the `listRule` is `null`, filtering or sorting through that relation returns 400. API rules and superusers see every record.

## Date macros

All in UTC: `@now`, `@yesterday`, `@tomorrow`, `@todayStart`, `@todayEnd`, `@monthStart`, `@monthEnd`, `@yearStart`, `@yearEnd`, and the numbers `@second`, `@minute`, `@hour`, `@day`, `@weekday` (0 = Sunday), `@month`, `@year`.

```
created >= @todayStart && created <= @todayEnd
```

## Functions

| Function | Example |
|---|---|
| `strftime(format, time, modifiers...)` | `strftime('%Y', created) = "2026"` |
| `geoDistance(lonA, latA, lonB, latB)` | Distance in kilometres: `geoDistance(address.lon, address.lat, 23.32, 42.69) < 25` |

## Sort

`sort` is a comma-separated list of fields, with `-` for descending: `-created,title`. Dot paths through relations work too. `@random` gives a random order, and `@rowid` the insertion order.

## Safety

Every value in a filter is sent to the database as a bound parameter, so a filter can't inject SQL.
