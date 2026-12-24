# Email

PyBase can send emails to the records of `auth` collections: to verify an address, reset a password, change an address, log in with a [one-time code](Auth.md#one-time-codes), and warn about logins from new devices.

## Set up SMTP

Emails are sent through your SMTP server. A superuser enters it in the [settings](Settings.md), along with the sender and the app's public address, which is used in the links:

```sh
curl -X PATCH http://127.0.0.1:8090/api/settings \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "meta": { "appName": "My app", "appURL": "https://example.com", "senderName": "My app", "senderAddress": "noreply@example.com" },
    "smtp": { "enabled": true, "host": "smtp.example.com", "port": 587, "username": "USER", "password": "PASSWORD" }
  }'
```

| Key | Default | Meaning |
|---|---|---|
| `smtp.enabled` | `false` | Without it, no email is sent. |
| `smtp.host`, `smtp.port` | `smtp.example.com`, `587` | The server. |
| `smtp.username`, `smtp.password` | empty | The login. The password is never returned by the API. |
| `smtp.tls` | `false` | `true` connects with TLS from the start (usually port 465). Otherwise the connection is upgraded with STARTTLS if the server supports it. |
| `smtp.requireTLS` | `false` | `true` sends no email when the connection can't be encrypted. The emails hold links and codes that log people in, so turn it on unless the mail server is on the same machine. The dashboard doesn't show this setting yet. |
| `smtp.authMethod` | empty | `PLAIN` or `LOGIN`. Empty means `PLAIN`. |
| `smtp.localName` | empty | The name PyBase introduces itself with. Empty means `localhost`. Some relays require a real one. |

If the connection can't be encrypted, the username and password are only sent to a server on the same machine.

Then send yourself a test:

```http
POST /api/settings/test/email
```

```json
{ "email": "you@example.com", "template": "verification", "collection": "users" }
```

`template` is `verification`, `password-reset`, `email-change`, `otp` or `login-alert`. `collection` is the auth collection whose template is used (`_superusers` by default). Returns 204, or 400 with the mail server's error.

## How the links work

The default emails link to a small page that PyBase serves at `{appURL}/_/`. It asks for what is needed and calls the confirm endpoint. To use your own pages, change the [templates](#templates) and send the token from the link to that endpoint yourself.

- A token only works for its own purpose and its own collection.
- It stops working when it expires, or when the record's password or email changes.
- The `request-verification` and `request-password-reset` endpoints return 204 whether or not the account exists, so they don't reveal who has one. The same email isn't sent again within 2 minutes.

## Verify an email

```http
POST /api/collections/{collection}/request-verification
```

```json
{ "email": "ann@example.com" }
```

Sends the link, unless the record is already verified. Then:

```http
POST /api/collections/{collection}/confirm-verification
```

```json
{ "token": "..." }
```

Sets `verified` to `true`. Both return 204. To let only verified users log in, set the collection's `authRule` to `verified = true`.

While an account isn't verified, anyone may have signed up with that address. So verification, password reset and login alert emails go to an unverified address at most 5 times an hour each, and [one-time codes](Auth.md#one-time-codes) 20 times, also if the account is deleted and made again. For this, `ann.lee+shop@example.com` and `annlee@example.com` are the same address. One IP address (for IPv6, one /64 network) can cause 100 of each kind an hour. Emails past these limits aren't sent, and the answer stays the same. Behind a proxy, set [`trustedProxy`](Settings.md#behind-a-proxy), or all visitors together count as one IP address.

## Reset a password

```http
POST /api/collections/{collection}/request-password-reset
```

```json
{ "email": "ann@example.com" }
```

```http
POST /api/collections/{collection}/confirm-password-reset
```

```json
{ "token": "...", "password": "a-new-password", "passwordConfirm": "a-new-password" }
```

Both return 204. The new password ends every earlier login and makes the link unusable. The record also becomes verified, because opening the link proves who owns the address.

## Change an email

Users can't change their `email` by updating their record. They ask for it while logged in:

```http
POST /api/collections/{collection}/request-email-change
```

```json
{ "newEmail": "new@example.com" }
```

The link is sent to the **new** address. Unlike the other two requests, this one waits for the email and returns 400 if it can't be sent. Per hour, it can be asked for 5 times by one user, 5 times for one new address, and 20 times from one IP address (for IPv6, one /64 network). Further requests get 429. For these limits, `ann.lee+shop@example.com` and `annlee@example.com` are the same address. Behind a proxy, set [`trustedProxy`](Settings.md#behind-a-proxy), or all visitors together count as one IP address.

To confirm, the password is needed too:

```http
POST /api/collections/{collection}/confirm-email-change
```

```json
{ "token": "...", "password": "the-current-password" }
```

Both return 204. The change ends every earlier login.

## Errors

Invalid input returns 400 `An error occurred while validating the submitted data.` with the field in `data`. The codes for `token`:

| Code | Meaning |
|---|---|
| `validation_invalid_token` | Expired, already used, or not a token of this kind. |
| `validation_token_collection_mismatch` | The token belongs to another collection. |
| `validation_token_email_mismatch` | The record's email has changed since. |
| `validation_invalid_token_email` | Someone else uses the new address by now. |

Superusers are always verified and change their email directly, so for `_superusers` only the password reset endpoints work. The others return 400.

## Login alerts

When a record logs in from a new combination of IP address and browser, its owner gets an email. The first login is never reported. PyBase remembers the last 5 devices of each record, and forgets them when the password changes.

Alerts are on by default and need SMTP. Turn them off with `"authAlert": {"enabled": false}` on the collection.

## Templates

Each auth collection has its own templates ([auth options](Collections.md#auth-options)), with a `subject` and an HTML `body`. These placeholders are replaced:

| Placeholder | Value |
|---|---|
| `{APP_NAME}`, `{APP_URL}` | From the settings |
| `{TOKEN}` | The token (not in login alerts and one-time codes) |
| `{OTP}`, `{OTP_ID}` | The code and its id (only in one-time codes, `otp.emailTemplate`) |
| `{ALERT_INFO}` | The time, IP address and browser (only in login alerts) |
| `{RECORD:field}` | A field of the record, e.g. `{RECORD:name}`. Hidden fields are not available. |

Record values are escaped in the body. A plain-text version is made from the HTML.
