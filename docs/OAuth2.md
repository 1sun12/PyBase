# OAuth2

Users can log in to an `auth` collection with their account at another service. The first login creates a record, and later ones find it again.

## Providers

| Name | Service |
|---|---|
| `google` | Google |
| `github` | GitHub |
| `oidc`, `oidc2`, `oidc3` | Any OpenID Connect service. Three names, so a collection can use three of them. |

`GET /api/collections/meta/oauth2-providers` returns this list to superusers.

## Set up

Register an app with the provider. You get a client id and a secret, and have to enter a [redirect URL](#redirect-urls). Then a superuser adds the provider to the collection:

```sh
curl -X PATCH http://127.0.0.1:8090/api/collections/users \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"oauth2": {"enabled": true, "providers": [{"name": "google", "clientId": "ID", "clientSecret": "SECRET"}]}}'
```

Sending `providers` replaces the list. A provider that was already there keeps what you don't send. Secrets are never returned by the API.

| Provider key | Meaning |
|---|---|
| `name`, `clientId`, `clientSecret` | Required. |
| `displayName` | The name to show on your login button. |
| `authURL`, `tokenURL` | The provider's endpoints. Required for `oidc`. |
| `userInfoURL` | Where the profile is read. Without it, an `oidc` provider's ID token is used. |
| `pkce` | `false` turns PKCE off, for providers that refuse it. |
| `extra.issuers` | The issuers accepted in an ID token. |

`extra.jwksURL` isn't supported yet. Set `userInfoURL` instead.

### Field mapping

`oauth2.mappedFields` names the record fields that a new user's profile is copied to: `id`, `name`, `username` and `avatarURL`. If the avatar field is a `file` field, the picture is downloaded. The built-in `users` collection already maps `name` and `avatar`.

## Log in

With the official JavaScript SDK, one call opens a popup and does the rest:

```js
const login = await client.collection("users").authWithOAuth2({ provider: "google" });
```

Without it:

1. Get the provider from [auth-methods](Auth.md#auth-methods). Keep its `state` and `codeVerifier`.
2. Send the user to its `authURL`, with your own redirect URL, URL-encoded, added at the end.
3. The provider sends the user back to that URL with `state` and `code`. Check that `state` is the one you kept.
4. Finish the login:

```http
POST /api/collections/{collection}/auth-with-oauth2
```

| Body field | Required | Description |
|---|---|---|
| `provider` | yes | The provider's name. |
| `code` | yes | The code from the redirect. |
| `codeVerifier` | with PKCE | The one from step 1. |
| `redirectURL` | yes | The same redirect URL as in step 2. |
| `createData` | no | More field values for a new record. |

Returns `token` and `record` like any login, plus `meta`: the profile (`id`, `name`, `username`, `email`, `avatarURL`, `rawUser`), the provider's `accessToken`, `refreshToken` and `expiry`, and `isNew` for a new record.

| Error | When |
|---|---|
| 400 `Failed to fetch OAuth2 user.` | The provider refused the code, or didn't return a usable profile. The server log has the reason. |
| 400 with `data` | The new record isn't valid, for example because a required field is missing. Send it in `createData`. |
| 401 with `mfaId` | The collection requires [MFA](Auth.md#mfa). |
| 403 | OAuth2 is off, or the collection's `createRule` is `null` and the user is new. |

## Redirect URLs

For the SDK's popup, register this address with the provider:

```
https://example.com/api/oauth2-redirect
```

Otherwise, register the page of your own app that handles step 3.

If the popup finishes the login from another IP address than the one that opened it (a phone that changes networks, or someone else's browser), the popup asks first: it shows both addresses, and the user confirms or cancels. A cancelled login reaches the app as an error.

Behind a proxy that isn't set up in [`trustedProxy`](Settings.md#behind-a-proxy), all visitors seem to have the same address, so the popup **always** asks. Set `trustedProxy` to get rid of the question.

PyBase recognizes a proxy by the headers that it adds, such as `X-Forwarded-For`. Caddy adds them on its own, but nginx only if you configure it as in [Running](Running.md).

## Which record is used

1. The record already linked to this account at the provider.
2. The logged-in record, if the request has a login from the same collection. This is how a user adds another way to log in.
3. The record with the same email address. Only addresses that the provider has verified count.
4. A new record. It must pass the collection's `createRule`, where `@request.context` is `oauth2`.

If the record wasn't verified before, someone else may have made it with the owner's address. So its password, its sessions and its earlier links stop working, and then it becomes verified.

The links are records of the `_externalAuths` collection. Users can list their own and delete them.

Superusers can't log in with OAuth2.
