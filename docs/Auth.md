# Auth

Records of `auth` collections can log in. The built-in `users` collection is one; `_superusers` is another, and its records are superusers. You can create more auth collections through the [Collections](Collections.md) API.

## Tokens

A login returns a token (a JWT). Send it in the `Authorization` header on later requests ([Overview](Overview.md#authentication)).

- By default a token is valid for 5 days, or 1 day for superusers. Set this per collection with `authToken.duration`.
- A token stops working when the record's password or email changes, after [logging out everywhere](#log-out-everywhere), or when the collection's `authToken.secret` changes. Get a new one with [auth-refresh](#refresh-a-token) before it expires.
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

`oauth2.providers` lists what a client needs to start an [OAuth2 login](OAuth2.md#log-in). The last three keys are kept for older clients.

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
| 429 | Too many failed logins, see below. |
| 403 `The collection is not configured to allow password authentication.` | `passwordAuth.enabled` is `false`. |
| 403 `The request doesn't satisfy the collection requirements to authenticate.` | The record doesn't match the collection's `authRule`. In that rule, `@request.context` is `password`. |

If the collection requires [MFA](#mfa), the answer is 401 with an `mfaId` instead.

**Failed logins** are counted per identity, whether or not the account exists: at most 100 an hour from all addresses together, and 20 an hour from one IP address. After that, logins with that identity from that address, or from everywhere, get 429, even with the right password. The last 5 devices (IP address and browser) that the account logged in from aren't blocked by this, so a stranger can't lock the owner out of them. Each has a limit of its own instead: 50 an hour. Changing the password forgets these devices.

A wrong `oldPassword` when [changing the password](Records.md), and a wrong password when [confirming a new email address](Email.md), count as failed logins too. This limit always applies, also when [rate limits](Settings.md#rate-limits) are off.

## One-time codes

Users can log in with a code sent to their email address. Turn it on for the collection with `{"otp": {"enabled": true}}`, and [set up SMTP](Email.md#set-up-smtp).

```http
POST /api/collections/{collection}/request-otp
```

```json
{ "email": "ann@example.com" }
```

Returns `{"otpId": "..."}`, whether or not the account exists. Then log in with the code:

```http
POST /api/collections/{collection}/auth-with-otp
```

```json
{ "otpId": "...", "password": "12345678" }
```

Returns the same shape as a password login.

- A code is valid for `otp.duration` seconds (180 by default) and works once. It has `otp.length` digits (8 by default, and at least 6).
- After 5 attempts, a code no longer works, not even with the right digits, and a new one is needed.
- A record can have 10 valid codes. After that, no more mail is sent, unless the newest one's attempts are used up: then a new code is sent.
- At most 5 codes an hour are emailed for requests from one IP address (for IPv6, one /64 network), and at most 20 per account. Requests from the last 5 devices that the account logged in from don't count towards those 20, so a stranger can't use them up for the owner. While an account isn't verified, both limits count per [email address](Email.md#verify-an-email) instead.
- A request past one of these limits still returns a new `otpId`, so the answer doesn't show whether the account exists. No code belongs to that ID: log in with the ID from the last email.
- Logging in with a code proves who owns the address, so the record becomes verified. If it wasn't before, and MFA is off, its old password stops working, because someone else may have set it.
- A wrong, used or expired code returns 400 `Invalid or expired OTP.` So do a code whose attempts are used up and an `otpId` that no code belongs to.

## MFA

With multi-factor authentication, a login needs two different methods, for example a password and a one-time code. Turn it on with `{"mfa": {"enabled": true}}`. At least two of password, one-time codes and OAuth2 must be enabled.

1. The first login returns **401** with an id instead of a token:

   ```json
   { "mfaId": "..." }
   ```

2. Log in with another method, and send that `mfaId` in the body or as a query parameter. The answer is a normal login.

The first step is valid for `mfa.duration` seconds (600 by default) and works once. To require MFA only for some records, set `mfa.rule` to a [filter](Filters.md), such as `role = "admin"`. Records that don't match it log in with one method.

## Refresh a token

```http
POST /api/collections/{collection}/auth-refresh
```

Requires a valid token from a record of the same collection. Returns the same shape as a login, with a new token and the current record.

| Error | When |
|---|---|
| 401 | No valid token. |
| 403 `The request requires auth record from {name} collection.` | The token belongs to a different collection (the message names the token's collection). |

## Log out everywhere

```http
POST /api/collections/{collection}/logout-everywhere
```

Requires a valid token from a record of the same collection. Ends all logins of this record on every device, the one that sent the request included, and returns 204. File tokens and links in emails stop working too. To log out on one device only, delete the token there.

A superuser can end the logins of any account by giving it a new token key:

```sh
curl -X PATCH http://127.0.0.1:8090/api/collections/users/records/RECORD_ID \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"tokenKey:autogenerate": ""}'
```

Whoever knows the password can log in again, so change it too if it may be known.

## Impersonate

```http
POST /api/collections/{collection}/impersonate/{id}
```

```json
{ "duration": 3600 }
```

Superusers only. Returns a login for another record, for example to see what that user sees, or to give a script its own access. `duration` is in seconds, and `0` or nothing uses the collection's own. The token can't be refreshed. It stops working when the record's password or email changes.

## Superusers

Superusers log in like any other record, through `/api/collections/_superusers/auth-with-password`. To create the first one, or reset a password, use the command line on the server:

```sh
pybase superuser upsert EMAIL PASSWORD
```

The most common passwords, such as `password123`, are refused for superusers.

If no superuser exists, `pybase serve` prints this hint when it starts.

For two-step login, turn on one-time codes for `_superusers`. That turns on MFA too, so every superuser then needs a password and a code. If email doesn't work, create a code on the server:

```sh
pybase superuser otp EMAIL
```

To let superusers in from chosen IP addresses only, set [`superuserIPs`](Settings.md#superuser-addresses).

## Creating users

Users sign up by creating a record in an auth collection, if its `createRule` allows it (the built-in `users` collection allows everyone):

```sh
curl -X POST http://127.0.0.1:8090/api/collections/users/records \
  -H "Content-Type: application/json" \
  -d '{"email": "ann@example.com", "password": "a-long-password", "passwordConfirm": "a-long-password"}'
```

Passwords must be 8 to 71 characters. Only the first 72 bytes count, and the rest is ignored. Accented letters take 2 bytes and most emoji 4, so a password of 40 accented letters works, but only its first 36 are checked.

To verify addresses and let users reset their password, see [Email](Email.md).
