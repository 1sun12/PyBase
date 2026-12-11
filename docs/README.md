# PyBase API documentation

This is the reference for the PyBase HTTP API: every endpoint a client can call, what it expects, and what it returns. It applies to PyBase 0.2.0.

## Pages

| Page | What it covers |
|---|---|
| [Overview](Overview.md) | Base URL, authentication, request bodies, the error format, API rules, health check |
| [Collections](Collections.md) | Creating and changing collections and their fields (superusers only) |
| [Records](Records.md) | Listing, viewing, creating, updating and deleting records; `expand` and `fields` |
| [Filters](Filters.md) | The filter and sort syntax used by queries, API rules and realtime |
| [Auth](Auth.md) | Password login, token refresh, auth methods, superusers |
| [Realtime](Realtime.md) | Live record changes over Server-Sent Events |

## Endpoint index

| Method | Path | Page |
|---|---|---|
| GET | `/api/health` | [Overview](Overview.md#health-check) |
| GET | `/api/collections` | [Collections](Collections.md#list-collections) |
| GET | `/api/collections/meta/scaffolds` | [Collections](Collections.md#scaffolds) |
| GET | `/api/collections/{collection}` | [Collections](Collections.md#view-a-collection) |
| POST | `/api/collections` | [Collections](Collections.md#create-a-collection) |
| PATCH | `/api/collections/{collection}` | [Collections](Collections.md#update-a-collection) |
| DELETE | `/api/collections/{collection}` | [Collections](Collections.md#delete-a-collection) |
| DELETE | `/api/collections/{collection}/truncate` | [Collections](Collections.md#truncate-a-collection) |
| GET | `/api/collections/{collection}/records` | [Records](Records.md#list-records) |
| GET | `/api/collections/{collection}/records/{id}` | [Records](Records.md#view-a-record) |
| POST | `/api/collections/{collection}/records` | [Records](Records.md#create-a-record) |
| PATCH | `/api/collections/{collection}/records/{id}` | [Records](Records.md#update-a-record) |
| DELETE | `/api/collections/{collection}/records/{id}` | [Records](Records.md#delete-a-record) |
| GET | `/api/collections/{collection}/auth-methods` | [Auth](Auth.md#auth-methods) |
| POST | `/api/collections/{collection}/auth-with-password` | [Auth](Auth.md#log-in-with-a-password) |
| POST | `/api/collections/{collection}/auth-refresh` | [Auth](Auth.md#refresh-a-token) |
| GET | `/api/realtime` | [Realtime](Realtime.md#connect) |
| POST | `/api/realtime` | [Realtime](Realtime.md#set-subscriptions) |

`{collection}` is always a collection name or id.

## Clients

The API is compatible with the official JavaScript SDK of the project PyBase is based on (see the Credits in the main [README](../README.md)). Any HTTP client works too: every example here uses `curl`.

## Not available yet

File uploads and downloads, batch requests, email flows (verification, password reset, email change), OTP, MFA, OAuth2, impersonation, view collections, settings, logs, backups and crons. These routes return 404 until they are added.
