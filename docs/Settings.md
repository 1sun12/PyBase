# Settings

The app's settings. **Both endpoints require a superuser token**: guests get 401, and other records get 403.

## View the settings

```http
GET /api/settings
```

Returns every setting. Passwords and secrets are never included. Only a new [webhook](Webhooks.md#add-a-webhook) shows its secret, once, in the answer that adds it.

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
| `logs.maxDays` | `5` | How many days of [logs](#logs) to keep. `0` stores none. |
| `logs.minLevel` | `0` | The lowest level to store: `-4` debug, `0` info, `4` warning, `8` error. |
| `logs.logIP`, `logs.logAuthId` | `true`, `false` | Store the visitor's IP address, and the id of the logged-in account. The id of [some accounts](#logs) is always stored. |
| `logs.maxDataSize` | `0` | The largest `data` of an entry in bytes. `0` means 16 KiB. |
| `backups.cron` | empty | When to make [scheduled backups](Backups.md#make-backups-on-a-schedule), as a [cron expression](Jobs.md#schedules). Empty means never. |
| `backups.cronMaxKeep` | `3` | How many scheduled backups to keep. `0` keeps all. |
| `rateLimits.*` | on for new installations | See [rate limits](#rate-limits). |
| `superuserIPs` | empty | The addresses superusers may use. See [superuser addresses](#superuser-addresses). |
| `trustedProxy.*` | empty | See [behind a proxy](#behind-a-proxy). |
| `smtp.*` | off | The mail server. See [Email](Email.md#set-up-smtp). |
| `webhooks` | empty | Addresses that are told about record changes. See [Webhooks](Webhooks.md). |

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

## Logs

PyBase stores every request in `pb_data/auxiliary.db`, in the table `_logs`, together with the messages of Python's `pybase` loggers. Superusers read and clear them [through the API](Logs.md). The `data` of a request looks like this:

```json
{"type":"request","method":"GET","status":404,"execTime":1.532,"auth":"users","userIP":"203.0.113.9","remoteIP":"127.0.0.1","url":"/api/nope","error":"The requested resource wasn't found.","details":{},"referer":"","userAgent":"curl/8.5.0"}
```

- `execTime` is in milliseconds. `auth` is the collection of the logged-in account, and empty for guests. Answers from 400 on have the level `8`, others `0`. Browser preflight requests (`OPTIONS`) aren't stored, and neither are successful requests to `/api/logs`.
- `authId` is the id of the logged-in account, and `loginId` the one of the account that a request tried to log in to, or whose password it had to give. The ids of superusers are always stored, and so is `loginId` when the request failed. Everything else needs `logs.logAuthId`. A failed login without `loginId` was for an account that doesn't exist.
- `userIP` is the visitor's address and `remoteIP` the one of the connection. They differ [behind a proxy](#behind-a-proxy).
- Login tokens and passwords are replaced by `***`: the parameters `token`, `password`, `passwordConfirm` and `oldPassword`, everything that looks like a PyBase token, and the code of an OAuth2 login. The `Authorization` header is never stored. Other parameters are, so don't put secrets of your own in a URL.
- Your own messages are stored too if their logger's name starts with `pybase.`: `logging.getLogger("pybase.shop").info("sold %s", name)`. If you set a level on the `pybase` logger yourself, lower messages aren't stored.
- Entries are written in groups, up to 3 seconds later, and when the server stops. If the log database can't be written, requests still work, and the reason is printed once.
- While the disk has less than 200 MB left, nothing is logged, so that the logs can't stop records from being saved.
- Entries larger than `logs.maxDataSize` are shortened, and get `"__pb_truncated__": true`.
- A [scheduled job](Jobs.md#pybases-own-jobs) deletes entries older than `logs.maxDays` every 6 hours, while the server runs. To clear all of them, use [`DELETE /api/logs`](Logs.md#clear-the-logs).
- Changing `logs.maxDays` or `logs.minLevel` deletes at once what the new values wouldn't store. `logs.maxDays` `0` deletes everything.

## Superuser addresses

With `superuserIPs` set, a stolen superuser password or token is useless from anywhere else:

```json
{ "superuserIPs": ["203.0.113.7", "10.0.0.0/8"] }
```

- The list takes single IP addresses and subnets, IPv4 and IPv6. An empty list allows every address.
- From any other address, superusers get 403 `Superusers aren't allowed from this IP address.` This covers every way to log in, password resets, existing tokens, and [file tokens](Files.md#protected-files). [Realtime](Realtime.md) clients of superusers get no more events there. Other accounts and guests aren't affected.
- **Behind a proxy, set [`trustedProxy`](#behind-a-proxy) first.** Until then, everyone has the address of the proxy.
- You can't lock yourself out by accident: a change of `superuserIPs` or `trustedProxy` that would exclude the address you send it from returns 400 with the code `validation_own_ip_missing`.

If your address changes later, set a new list on the server, or clear it by giving no address. Then restart PyBase, because a running server doesn't notice the change:

```sh
pybase superuser ips 203.0.113.7 10.0.0.0/8
pybase superuser ips
```

## Behind a proxy

If PyBase runs behind a reverse proxy, every request seems to come from the proxy, and **all your visitors share one rate limit**, the 10 parallel requests and the memory for large bodies. Name the header in which your proxy sends the visitor's address:

```json
{ "trustedProxy": { "headers": ["X-Forwarded-For"] } }
```

Only do this when PyBase can't be reached except through the proxy, and the proxy sets the header itself. Otherwise visitors can fake their address. If the header holds several addresses, the last one is used, or the first with `trustedProxy.useLeftmostIP`.

While it isn't set, the popup of an [OAuth2 login](OAuth2.md#redirect-urls) always asks for a confirmation.

## Not available yet

The other keys are stored for compatibility, and their features don't exist yet. Turning one on returns 400 with the code `validation_not_supported`, so you can't rely on something that isn't there: `s3.enabled` and `backups.s3.enabled`.
