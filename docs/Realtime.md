# Realtime

Clients can receive record changes as they happen, over [Server-Sent Events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events) (SSE). It takes two requests: one long-lived `GET` that receives events, and a `POST` that says which events you want.

```
client                                   server
  GET  /api/realtime          ───────►   opens the event stream
                              ◄───────   PB_CONNECT {clientId}
  POST /api/realtime          ───────►   {clientId, subscriptions}  (with Authorization)
                              ◄───────   204
  ... a matching record changes ...
                              ◄───────   event: posts/*  data: {action, record}
```

## Connect

```http
GET /api/realtime
```

Opens an SSE stream (`Content-Type: text/event-stream`). The first event is `PB_CONNECT`:

```
id:Xr1kq8...40 characters...
event:PB_CONNECT
data:{"clientId":"Xr1kq8...40 characters..."}
```

Every event's `id:` line is the client id. In a browser, `EventSource` exposes it as `lastEventId`.

- The connection closes after 5 minutes without an event, or 30 minutes in total. Reconnect and subscribe again; each connection is a new client.
- A client that doesn't read its events is disconnected once about 4 MB of them are waiting. It has missed events then, so load the records again after you reconnect.
- Every change is checked against the subscriptions of all clients, and the save waits for that. So a client is disconnected when checking its subscriptions takes more than 0.1 seconds of processor time for one change. All clients of one IP address share 1 second, which refills by 0.25 seconds each second. Only options and the 11th and further matching topics of a client count, and superusers have no limit. If the log says that this happens to normal clients, use simpler filters. Behind a proxy, set [`trustedProxy`](Settings.md#behind-a-proxy), or all visitors count as one address.
- One IP address can have 1000 streams open, and all together 10,000. There are fewer places if the system allows PyBase [few open files](Running.md#known-limits), because streams may use only half of them. A client that finds no place gets 429. Behind a proxy, set [`trustedProxy`](Settings.md#behind-a-proxy), or all visitors count as one address.
- The stream itself carries no auth (browsers can't send headers on an `EventSource`). Auth is set by the subscription request.

## Set subscriptions

```http
POST /api/realtime
```

```json
{ "clientId": "Xr1kq8...", "subscriptions": ["posts/*", "posts/ra0f8kqh2m1x9vb"] }
```

Send your `Authorization` header here: the client receives events as that record. Each request **replaces** the whole subscription list. Send an empty list to unsubscribe from everything. Returns 204.

| Error | When |
|---|---|
| 400 | `clientId` missing, more than 1000 subscriptions, or one longer than 2500 characters. |
| 401 | The token is invalid, or its login ended while the request was running. |
| 403 `The current and the previous request authorization don't match.` | The client already has a login and this request uses a different one. Going from guest to logged in is allowed. |
| 404 `Missing or invalid client id.` | No open stream has this id. |

## Topics

| Topic | Events | Checked against |
|---|---|---|
| `{collection}/*` | Every record of the collection | `listRule` |
| `{collection}/{recordId}` | One record | `viewRule` |

`{collection}` can be the name or the id. A record is only sent to clients its rule allows, evaluated as the client's logged-in record (or as a guest). Superusers receive everything, including hidden fields.

### Options

A topic can carry options, as URL-encoded JSON after `?options=`:

```
posts/*?options=%7B%22query%22%3A%7B%22filter%22%3A%22status%3D'live'%22%2C%22expand%22%3A%22author%22%7D%7D
```

which decodes to:

```json
{ "query": { "filter": "status='live'", "expand": "author", "fields": "id,title,expand" }, "headers": {} }
```

- `query.filter` sends only the records that also match this [filter](Filters.md). `@request.*`, `@collection.*`, hidden fields and password fields in it are for superusers only.
- `query.expand` and `query.fields` work as on the [record endpoints](Records.md#expand).
- `query` and `headers` are visible to API rules as `@request.query.*` and `@request.headers.*`. The headers of the subscription request itself are visible too, and win over an option with the same name.

**Clients choose these options.** A rule can't trust a header that your proxy sets only for some visitors, because the others can send it as an option. Let the proxy set it for everyone, with another value.

## Events

The event name is the **exact topic string** you subscribed with, options included. The data is:

```json
{ "action": "create", "record": { "id": "ra0f8kqh2m1x9vb", "collectionName": "posts", "title": "Hello", "...": "..." } }
```

`action` is `create`, `update` or `delete`. Events are only sent after the change is committed to the database, so a change that fails or is rolled back is never announced. If a record is changed twice at nearly the same moment, the two events can arrive in either order, or both show the newer version.

## Auth changes

A subscription request may come from another IP address than the stream, for example when a phone changes networks. It must carry the same login as the requests before it.

If the client's logged-in record is deleted, changes its password or email, or its collection's token secret changes, the client keeps its stream but continues as a guest. Send a new subscription request with a fresh token to log in again.

## Example (browser)

```js
const base = "http://127.0.0.1:8090";
const events = new EventSource(`${base}/api/realtime`);

events.addEventListener("PB_CONNECT", async (e) => {
  await fetch(`${base}/api/realtime`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: token },
    body: JSON.stringify({ clientId: e.lastEventId, subscriptions: ["posts/*"] }),
  });
});

events.addEventListener("posts/*", (e) => {
  const { action, record } = JSON.parse(e.data);
  console.log(action, record.id);
});
```

The official JavaScript SDK does all of this for you with `collection("posts").subscribe("*", callback)`.
