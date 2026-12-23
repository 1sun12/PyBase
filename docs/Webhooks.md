# Webhooks

A webhook tells another service about record changes: PyBase sends a signed `POST` request to an address that you choose. To run your own code on a change, use a [hook](Python.md#hooks) instead.

**Only superusers can see and change webhooks.** They are part of the [settings](Settings.md).

## Add a webhook

```sh
curl -X PATCH http://127.0.0.1:8090/api/settings \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"webhooks": [{"name": "Search index", "url": "https://example.com/hook", "collections": ["posts"], "events": ["create", "update", "delete"]}]}'
```

The answer holds the settings, with the new webhook in them:

```json
{
  "id": "k3v9x0q2m7c1b8z",
  "name": "Search index",
  "url": "https://example.com/hook",
  "collections": ["pbc_1125843985"],
  "events": ["create", "update", "delete"],
  "enabled": true,
  "secret": "whsec_C2FVsBQIhrscChlQIMV+b5sSYspob7oD0VmZ5yKSNTI="
}
```

**Save the `secret` now.** PyBase makes it and shows it only this one time. The receiver needs it to [check the requests](#check-a-request). To get a new secret, delete the webhook and add it again.

| Key | Meaning |
|---|---|
| `name` | Up to 100 characters, for you and the logs. |
| `url` | An `http` or `https` address without a user name. Prefer `https`: over `http`, others on the way can read the records. |
| `collections` | Names or ids, at least one. They are stored as ids, so renaming a collection changes nothing. [Views](Views.md) don't work, because they have no changes of their own. |
| `events` | At least one of `create`, `update` and `delete`. |
| `enabled` | `true` unless you say otherwise. |

There can be 20 webhooks. Every change to them is written to the [logs](Settings.md#logs) with the id of the superuser.

## Change or delete one

Sending `webhooks` replaces the whole list, so **a webhook that you leave out is deleted**. Name each one that you want to keep by its `id`. Keys that you leave out keep their value:

```json
{ "webhooks": [{ "id": "k3v9x0q2m7c1b8z", "enabled": false }, { "id": "a8d0f2h4j6l8n1p" }] }
```

An item without an `id`, or with an unknown one, is added as a new webhook.

## Send a test

```http
POST /api/settings/test/webhook
```

```sh
curl -X POST http://127.0.0.1:8090/api/settings/test/webhook \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" -d '{"id": "k3v9x0q2m7c1b8z"}'
```

Sends an event of the type `webhook.test` with empty `data`, also if the webhook is switched off. Returns the status code of the receiver, whatever it is, but never its answer:

```json
{"status":204}
```

If there was no valid answer, you get a 400 with the reason, for example `Failed to send the test webhook: timed out.`

## What is sent

```http
POST /hook
Content-Type: application/json
webhook-id: msg_h2kX0aQ9ZrT5vN8cJ4mW7pLs
webhook-timestamp: 1767225600
webhook-signature: v1,K5oZfzN95Z9UVu1EsfQmfVNQhnkZ2pj9o9NDN/H/pI4=
```

```json
{
  "type": "record.create",
  "timestamp": "2026-01-01T00:00:00.000Z",
  "data": {
    "collection": "posts",
    "record": { "collectionId": "pbc_1125843985", "collectionName": "posts", "id": "f0c2x9m4k7q1z8b", "title": "Hello" }
  }
}
```

- `type` is `record.create`, `record.update` or `record.delete`, and `timestamp` is the time of the change, in UTC.
- The record is as this change left it. For a delete, it's the record as it was before.
- Hidden fields, passwords and `tokenKey` are never sent. An `email` is only sent if the record's `emailVisibility` is on. All other fields are sent, **whatever the collection's API rules are**, and `on_record_enrich` hooks don't run.
- An event is sent for every change through the API, a batch, the dashboard or `app.records()`, and for records that a cascade changes or deletes. Changes made with SQL directly send nothing.
- A change that fails or is rolled back sends nothing.

## Check a request

Anyone can send a request to your receiver, so check the signature before you trust one. PyBase signs the way the [Standard Webhooks](https://www.standardwebhooks.com) specification describes, and there are libraries for many languages. In Python, with `pip install standardwebhooks`:

```python
from standardwebhooks import Webhook

event = Webhook("whsec_...").verify(body, headers)  # raises an error if the signature or the time is wrong
```

Give it the body exactly as it arrived, before any JSON parsing.

## Where requests may go

PyBase sends requests only to the public internet. Addresses of this machine, private networks and link-local addresses are refused, also when a public name leads to one. Redirects aren't followed, and proxy variables such as `HTTPS_PROXY` are ignored.

To reach a server on your own network, allow it in the [app file](Python.md#the-app-file). The API can't change this list, so a stolen superuser login can't either:

```python
app = PyBase(webhook_hosts=["tasks.lan:3000"])
```

Write the host as it is in the webhook's `url`. Without a port, 80 and 443 are allowed.

## Slow and failing receivers

- Requests are sent after the change is saved, so a receiver never delays a save. Each webhook has its own queue, and sends one request at a time.
- A request may take 10 seconds in total. Answer quickly, and do slow work afterwards.
- Every status from 200 to 299 counts as success. Anything else is written to the [logs](Settings.md#logs) as a warning.
- **A request that fails is sent again** after 1 minute, 10 minutes and 1 hour, also if the server was restarted in between. After that it's given up, so don't rely on webhooks alone to keep two systems the same.
- **A request can arrive twice, or in a different order.** Every try has the same `webhook-id`, so skip the ones that you have already handled. The `timestamp` in the body is the time of the change, and stays the same too.
- At most 1,000 requests, or 16 MB, wait for one webhook. Further ones are dropped, with a warning in the logs.
- When the server stops, waiting requests get up to 10 seconds, and the rest is sent after the next start. After a crash, those that hadn't been tried yet are lost.
- If you switch a webhook off or delete it, its waiting requests aren't sent.

## List the deliveries

```http
GET /api/webhooks/deliveries
```

What was sent in the last 7 days, one entry for each event and webhook:

```sh
curl -G http://127.0.0.1:8090/api/webhooks/deliveries -H "Authorization: $TOKEN" \
  --data-urlencode 'filter=state = "waiting"' --data-urlencode 'sort=-created'
```

```json
{
  "page": 1,
  "perPage": 30,
  "totalItems": 1,
  "totalPages": 1,
  "items": [
    {
      "id": "msg_h2kX0aQ9ZrT5vN8cJ4mW7pLs",
      "webhook": "k3v9x0q2m7c1b8z",
      "event": "record.create",
      "state": "waiting",
      "status": 503,
      "error": "answered with 503",
      "tries": 1,
      "created": "2026-01-01 00:00:00.120Z",
      "updated": "2026-01-01 00:00:00.120Z",
      "nextTry": "2026-01-01 00:01:00.120Z"
    }
  ]
}
```

| Key | Meaning |
|---|---|
| `id` | The `webhook-id` of the request. |
| `state` | `delivered`, `waiting` for the next try, `failed` for good, or `stopped`, because the webhook was switched off or deleted. |
| `status` | The status code of the last answer, or `0` if there was none. `error` says what went wrong. |
| `updated`, `nextTry` | The times of the last try and the next one. |

`page`, `perPage`, `sort`, `filter` and `skipTotal` work as for [records](Records.md#list-records), with all of these keys. What the receiver answered is never stored. What was sent is only kept while the state is `waiting`, and never shown. The list is in `auxiliary.db`, like the logs. While the disk has less than 200 MB left, a request that fails isn't kept for another try.

## Send a delivery again

```http
POST /api/webhooks/deliveries/{id}/retry
```

Sends a waiting delivery now, and returns it as in the list, whether it worked or not. The planned tries stay as they are. Other deliveries return 400, because their content is deleted, and so do those of a webhook that is switched off.
