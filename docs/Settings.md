# Settings

The app's settings. **Both endpoints require a superuser token**: guests get 401, and other records get 403.

## View the settings

```http
GET /api/settings
```

Returns every setting. Passwords and secrets are never included.

## Update the settings

```http
PATCH /api/settings
```

Send only the keys to change. Nested objects are merged, and lists are replaced.

```sh
curl -X PATCH http://127.0.0.1:8090/api/settings \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"meta": {"appName": "My app"}, "batch": {"enabled": true, "maxRequests": 100}}'
```

Returns the updated settings. A value of the wrong type returns 400 `An error occurred while loading the submitted data.`, and an invalid value returns 400 `An error occurred while saving the new settings.` with details in `data`.

## Keys

| Key | Default | Meaning |
|---|---|---|
| `batch.enabled` | `false` | Allows [batch requests](Batch.md). |
| `batch.maxRequests` | `50` | The most requests in one batch. |
| `batch.timeout` | `3` | Seconds a batch may take. |
| `batch.maxBodySize` | `0` | The largest batch body in bytes. `0` means 128 MiB. |
| `meta.appName`, `meta.appURL` | `Acme`, `http://localhost:8090` | The app's name and public address, used in [emails](Email.md) and their links. |
| `meta.senderName`, `meta.senderAddress` | `Support`, `support@example.com` | The sender of emails. |
| `rateLimits.*` | on for new installations | See [rate limits](#rate-limits). |
| `trustedProxy.*` | empty | See [behind a proxy](#behind-a-proxy). |
| `smtp.*` | off | The mail server. See [Email](Email.md#set-up-smtp). |

## Rate limits

Rate limits cap how many requests one IP address can send in a period. A request over the limit gets 429. New installations start with them on. An installation from before 0.2.4 keeps them off until you turn them on:

```sh
curl -X PATCH http://127.0.0.1:8090/api/settings \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"rateLimits": {"enabled": true}}'
```

`rateLimits.rules` is a list, and sending it replaces the whole list. These are the default rules:

```json
[
  { "label": "*:auth", "audience": "", "duration": 3, "maxRequests": 2 },
  { "label": "*:create", "audience": "", "duration": 5, "maxRequests": 20 },
  { "label": "/api/batch", "audience": "", "duration": 1, "maxRequests": 3 },
  { "label": "/api/", "audience": "", "duration": 10, "maxRequests": 300 }
]
```

| Key | Meaning |
|---|---|
| `label` | What the rule covers (see below). |
| `maxRequests`, `duration` | At most this many requests in this many seconds. |
| `audience` | Empty for everyone, `@guest` for guests, `@auth` for logged-in users. |

| Label | Covers |
|---|---|
| `posts:create` | One action on one collection |
| `*:create` | That action on every collection, each counted separately |
| `POST /api/batch` | One method and path |
| `/api/batch` | One path, every method |
| `/api/` | Every path that starts with it (it must end with `/`) |

The actions are `list`, `view`, `create`, `update`, `delete`, `file`, `auth` (every way to log in), `authWithPassword`, `authWithOTP`, `authWithOAuth2`, `requestOTP`, `authRefresh`, `listAuthMethods`, `requestPasswordReset`, `confirmPasswordReset`, `requestVerification`, `confirmVerification`, `requestEmailChange` and `confirmEmailChange`.

Only the most specific matching rule applies, in the order of the table. Superusers and the addresses in `rateLimits.excludedIPs` (single IPs, or subnets like `10.0.0.0/8`) are never limited. The items of a batch are counted one by one. Counters are kept in memory, so a restart clears them.

Apart from these rules, PyBase works on at most 10 requests per address at the same time, and on fewer while several addresses send slow ones, so that some room is always left for others. Further ones wait for their turn, they aren't refused. This is always on, for everyone, and open realtime connections don't count.

Request bodies over 64 KB share the memory in the same way: 256 MiB for all of them together, and 32 MiB per address, or one larger body. Uploaded files over 1 MB (or smaller ones, when the memory runs short) go to the disk and don't count. A body that doesn't fit yet waits, and gets a 429 after 30 seconds. A body over 32 MiB that isn't a form needs a `Content-Length` header.

## Behind a proxy

If PyBase runs behind a reverse proxy, every request seems to come from the proxy, and **all your visitors share one rate limit**, the 10 parallel requests and the memory for large bodies. Name the header in which your proxy sends the visitor's address:

```json
{ "trustedProxy": { "headers": ["X-Forwarded-For"] } }
```

Only do this when PyBase can't be reached except through the proxy, and the proxy sets the header itself. Otherwise visitors can fake their address. If the header holds several addresses, the last one is used, or the first with `trustedProxy.useLeftmostIP`.

## Not available yet

The other keys are stored for compatibility, and their features don't exist yet. Turning one on returns 400 with the code `validation_not_supported`, so you can't rely on something that isn't there: `s3.enabled`, `backups.cron`, `backups.s3.enabled` and `superuserIPs`.
