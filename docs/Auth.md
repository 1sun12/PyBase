# Auth

Records of `auth` collections can log in. The built-in `users` collection is one; `_superusers` is another, and its records are superusers. You can create more auth collections through the [Collections](Collections.md) API.

## Tokens

A login returns a token (a JWT). Send it in the `Authorization` header on later requests ([Overview](Overview.md#authentication)).

- By default a token is valid for 5 days, or 1 day for superusers. Set this per collection with `authToken.duration`.
- A token stops working when the record's password or email changes, or when the collection's `authToken.secret` changes. Get a new one with [auth-refresh](#refresh-a-token) before it expires.
- The token payload holds `id`, `collectionId`, `type` (`"auth"`), `refreshable` and `exp`.

## Auth methods

```http
GET /api/collections/{collection}/auth-methods
```

Which login methods the collection allows. Public.

```json
{
  "password": { "enabled": true, "identityFields": ["email"] },
  "oauth2": { "enabled": false, "providers": [] },
  "mfa": { "enabled": false, "duration": 0 },
  "otp": { "enabled": false, "duration": 0 },
  "authProviders": [],
  "usernamePassword": false,
  "emailPassword": true
}
```

The last three keys are kept for older clients. OAuth2, MFA and OTP are not supported yet.

Errors: 404 `Missing or invalid collection context.` if the collection doesn't exist; 404 `Missing or invalid auth collection context.` if it isn't an auth collection.

## Log in with a password

```http
POST /api/collections/{collection}/auth-with-password
```

| Body field | Required | Description |
|---|---|---|
| `identity` | yes | The value of an identity field, by default the email. |
| `password` | yes | The password. |
| `identityField` | no | Which identity field to search. By default each one in `passwordAuth.identityFields` is tried, email first. |

```sh
curl -X POST http://127.0.0.1:8090/api/collections/users/auth-with-password \
  -H "Content-Type: application/json" \
  -d '{"identity": "ann@example.com", "password": "a-long-password"}'
```

```json
{
  "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "record": {
    "id": "2ediaaqukossa1n",
    "collectionId": "_pb_users_auth_",
    "collectionName": "users",
    "email": "ann@example.com",
    "emailVisibility": false,
    "verified": false,
    "name": "",
    "avatar": "",
    "created": "2026-01-31 13:45:00.000Z",
    "updated": "2026-01-31 13:45:00.000Z"
  }
}
```

The response always includes the record's own email. `expand` and `fields` query parameters work here too.

| Error | When |
|---|---|
| 400 `Failed to authenticate.` | Wrong identity or password (deliberately the same message for both). |
| 400 `An error occurred while validating the submitted data.` | `identity` or `password` missing, or an `identityField` that isn't allowed. |
| 403 `The collection is not configured to allow password authentication.` | `passwordAuth.enabled` is `false`. |
| 403 `The request doesn't satisfy the collection requirements to authenticate.` | The record doesn't match the collection's `authRule`. In that rule, `@request.context` is `password`. |

## Refresh a token

```http
POST /api/collections/{collection}/auth-refresh
```

Requires a valid token from a record of the same collection. Returns the same shape as a login, with a new token and the current record.

| Error | When |
|---|---|
| 401 | No valid token. |
| 403 `The request requires auth record from {name} collection.` | The token belongs to a different collection (the message names the token's collection). |

## Superusers

Superusers log in like any other record, through `/api/collections/_superusers/auth-with-password`. To create the first one, or reset a password, use the command line on the server:

```sh
pybase superuser upsert EMAIL PASSWORD
```

If no superuser exists, `pybase serve` prints this hint when it starts.

## Creating users

Users sign up by creating a record in an auth collection, if its `createRule` allows it (the built-in `users` collection allows everyone):

```sh
curl -X POST http://127.0.0.1:8090/api/collections/users/records \
  -H "Content-Type: application/json" \
  -d '{"email": "ann@example.com", "password": "a-long-password", "passwordConfirm": "a-long-password"}'
```

Passwords must be 8 to 71 characters.

To verify addresses and let users reset their password, see [Email](Email.md).
