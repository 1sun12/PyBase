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
| `smtp.*` | off | The mail server. See [Email](Email.md#set-up-smtp). |

## Not available yet

The other keys are stored for compatibility, and their features don't exist yet. Turning one on returns 400 with the code `validation_not_supported`, so you can't rely on something that isn't there: `s3.enabled`, `backups.cron`, `backups.s3.enabled`, `rateLimits.enabled`, `superuserIPs` and `trustedProxy.headers`.
