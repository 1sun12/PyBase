# Batch

A batch creates, updates and deletes several records in one request and one transaction: either every change is saved, or none is.

Batch requests are **off by default**. A superuser turns them on in the [settings](Settings.md):

```sh
curl -X PATCH http://127.0.0.1:8090/api/settings \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"batch": {"enabled": true}}'
```

## Send a batch

```http
POST /api/batch
```

```json
{
  "requests": [
    { "method": "POST", "url": "/api/collections/posts/records", "body": { "title": "Hello" } },
    { "method": "PATCH", "url": "/api/collections/posts/records/ra0f8kqh2m1x9vb", "body": { "title": "Updated" } },
    { "method": "DELETE", "url": "/api/collections/comments/records/c1a2b3c4d5e6f7g" }
  ]
}
```

Only these requests are allowed:

| Method | URL | Effect |
|---|---|---|
| `POST` | `/api/collections/{collection}/records` | Create |
| `PATCH` | `/api/collections/{collection}/records/{id}` | Update |
| `PUT` | `/api/collections/{collection}/records` | Update the record whose `id` is in the body, or create it if it doesn't exist |
| `DELETE` | `/api/collections/{collection}/records/{id}` | Delete |

- The URL may have the `expand` and `fields` query parameters.
- Each request follows the collection's [API rules](Overview.md#api-rules), where `@request.context` is `batch`.
- The whole batch runs as the caller of `/api/batch`. A request may have a `headers` object, but an `Authorization` header in it is ignored, and so are the `trustedProxy` headers.
- The `headers` of a request can only add headers that the batch request itself doesn't have. The client chooses them, so a rule shouldn't trust a header that your proxy only sets sometimes. Let the proxy always set it, or remove it.
- The requests run in order, and a later one sees the changes of the earlier ones.

Returns one result per request, in the same order:

```json
[
  { "status": 200, "body": { "id": "...", "title": "Hello" } },
  { "status": 200, "body": { "id": "ra0f8kqh2m1x9vb", "title": "Updated" } },
  { "status": 204, "body": null }
]
```

## Files in a batch

Send `multipart/form-data`, with the JSON above in a part named `@jsonPayload`. Name each file `requests.N.field`, where `N` is the position of its request, starting at 0:

```sh
curl -X POST http://127.0.0.1:8090/api/batch -H "Authorization: $TOKEN" \
  -F '@jsonPayload={"requests":[{"method":"POST","url":"/api/collections/docs/records","body":{"title":"Report"}}]}' \
  -F 'requests.0.attachment=@report.pdf'
```

## Errors

If one request fails, everything is rolled back, and the answer names the request by its position:

```json
{
  "status": 400,
  "message": "Batch transaction failed.",
  "data": {
    "requests": {
      "1": {
        "code": "batch_request_failed",
        "message": "Batch request failed.",
        "response": {
          "status": 400,
          "message": "Failed to create record.",
          "data": { "title": { "code": "validation_required", "message": "Cannot be blank." } }
        }
      }
    }
  }
}
```

| Error | When |
|---|---|
| 403 `Batch requests are not allowed.` | Batch is off in the settings. |
| 400 `Invalid batch request data.` | There are no requests, or more than `maxRequests`. |
| 400 `Failed to read the submitted batch data.` | The body has the wrong shape. |
| 400 `Batch transaction failed.` | A request failed, or the batch took longer than `timeout`. |
| 413 | The body is larger than `maxBodySize`. |

A database query still running at the timeout is stopped. Slow Python code, such as a hook, is checked between requests, so it can exceed the timeout. The limits are in the [settings](Settings.md#keys).
