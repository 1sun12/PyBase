# PyBase documentation

Everything you need to use PyBase. These pages describe `main`, which is newer than 0.3.0 on PyPI. New here? Start with [Getting started](GettingStarted.md).

## Guides

| Page | What it covers |
|---|---|
| [Getting started](GettingStarted.md) | From nothing to a small app |
| [Dashboard](Dashboard.md) | Collections, records and settings in the browser |
| [Python](Python.md) | Hooks, your own routes, and using the data from Python |
| [Scheduled jobs](Jobs.md) | Run Python functions on a schedule |
| [Migrations](Migrations.md) | Repeat a change to the data on every server |
| [Running PyBase](Running.md) | Commands, servers and proxies, backups, upgrades, and a checklist |

## API reference

Every endpoint a client can call, what it expects, and what it returns.

| Page | What it covers |
|---|---|
| [Overview](Overview.md) | Base URL, authentication, request bodies, the error format, API rules, health check |
| [Collections](Collections.md) | Creating and changing collections and their fields (superusers only) |
| [Views](Views.md) | Read-only collections made from an SQL query |
| [Records](Records.md) | Listing, viewing, creating, updating and deleting records; `expand` and `fields` |
| [Filters](Filters.md) | The filter and sort syntax used by queries, API rules and realtime |
| [Auth](Auth.md) | Password login, one-time codes, MFA, token refresh, impersonation, superusers |
| [OAuth2](OAuth2.md) | Log in with Google, GitHub or OpenID Connect |
| [Email](Email.md) | SMTP setup, email verification, password reset, email change, login alerts |
| [Realtime](Realtime.md) | Live record changes over Server-Sent Events |
| [Files](Files.md) | Uploading, downloading, thumbnails and protected files |
| [Batch](Batch.md) | Several record changes in one transaction |
| [Backups](Backups.md) | Making, downloading, uploading, deleting and restoring backups (superusers only) |
| [SQL](SQL.md) | Running one SQL statement (superusers only) |
| [Webhooks](Webhooks.md) | Tell other services about record changes (superusers only) |
| [Logs](Logs.md) | Reading, counting and clearing the logs (superusers only) |
| [Settings](Settings.md) | The app's settings (superusers only) |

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
| PUT | `/api/collections/import` | [Collections](Collections.md#import-collections) |
| POST | `/api/collections/meta/dry-run-view` | [Views](Views.md#try-a-query) |
| GET | `/api/collections/{collection}/records` | [Records](Records.md#list-records) |
| GET | `/api/collections/{collection}/records/{id}` | [Records](Records.md#view-a-record) |
| POST | `/api/collections/{collection}/records` | [Records](Records.md#create-a-record) |
| PATCH | `/api/collections/{collection}/records/{id}` | [Records](Records.md#update-a-record) |
| DELETE | `/api/collections/{collection}/records/{id}` | [Records](Records.md#delete-a-record) |
| GET | `/api/collections/{collection}/auth-methods` | [Auth](Auth.md#auth-methods) |
| POST | `/api/collections/{collection}/auth-with-password` | [Auth](Auth.md#log-in-with-a-password) |
| POST | `/api/collections/{collection}/request-otp` | [Auth](Auth.md#one-time-codes) |
| POST | `/api/collections/{collection}/auth-with-otp` | [Auth](Auth.md#one-time-codes) |
| POST | `/api/collections/{collection}/auth-with-oauth2` | [OAuth2](OAuth2.md#log-in) |
| GET, POST | `/api/oauth2-redirect` | [OAuth2](OAuth2.md#redirect-urls) |
| POST | `/api/oauth2-redirect/confirm` | [OAuth2](OAuth2.md#redirect-urls) |
| GET | `/api/collections/meta/oauth2-providers` | [OAuth2](OAuth2.md#providers) |
| POST | `/api/collections/{collection}/auth-refresh` | [Auth](Auth.md#refresh-a-token) |
| POST | `/api/collections/{collection}/impersonate/{id}` | [Auth](Auth.md#impersonate) |
| POST | `/api/collections/{collection}/request-verification` | [Email](Email.md#verify-an-email) |
| POST | `/api/collections/{collection}/confirm-verification` | [Email](Email.md#verify-an-email) |
| POST | `/api/collections/{collection}/request-password-reset` | [Email](Email.md#reset-a-password) |
| POST | `/api/collections/{collection}/confirm-password-reset` | [Email](Email.md#reset-a-password) |
| POST | `/api/collections/{collection}/request-email-change` | [Email](Email.md#change-an-email) |
| POST | `/api/collections/{collection}/confirm-email-change` | [Email](Email.md#change-an-email) |
| GET | `/api/realtime` | [Realtime](Realtime.md#connect) |
| POST | `/api/realtime` | [Realtime](Realtime.md#set-subscriptions) |
| GET | `/api/files/{collection}/{recordId}/{filename}` | [Files](Files.md#download) |
| POST | `/api/files/token` | [Files](Files.md#protected-files) |
| POST | `/api/batch` | [Batch](Batch.md#send-a-batch) |
| GET | `/api/crons` | [Scheduled jobs](Jobs.md#list-the-jobs) |
| POST | `/api/crons/{id}` | [Scheduled jobs](Jobs.md#run-a-job-now) |
| GET | `/api/backups` | [Backups](Backups.md#list-the-backups) |
| POST | `/api/backups` | [Backups](Backups.md#make-a-backup) |
| POST | `/api/backups/upload` | [Backups](Backups.md#upload-a-backup) |
| GET | `/api/backups/{key}` | [Backups](Backups.md#download-a-backup) |
| POST | `/api/backups/{key}/restore` | [Backups](Backups.md#restore-a-backup) |
| DELETE | `/api/backups/{key}` | [Backups](Backups.md#delete-a-backup) |
| GET | `/api/logs` | [Logs](Logs.md#list-the-logs) |
| GET | `/api/logs/stats` | [Logs](Logs.md#count-the-logs) |
| GET | `/api/logs/{id}` | [Logs](Logs.md#view-an-entry) |
| DELETE | `/api/logs` | [Logs](Logs.md#clear-the-logs) |
| POST | `/api/sql` | [SQL](SQL.md#run-a-query) |
| GET | `/api/settings` | [Settings](Settings.md#view-the-settings) |
| PATCH | `/api/settings` | [Settings](Settings.md#update-the-settings) |
| POST | `/api/settings/test/email` | [Email](Email.md#set-up-smtp) |
| POST | `/api/settings/test/webhook` | [Webhooks](Webhooks.md#send-a-test) |
| GET | `/api/webhooks/deliveries` | [Webhooks](Webhooks.md#list-the-deliveries) |
| POST | `/api/webhooks/deliveries/{id}/retry` | [Webhooks](Webhooks.md#send-a-delivery-again) |

`{collection}` is always a collection name or id.

## Clients

The API is compatible with the official JavaScript SDK of the project PyBase is based on (see the Credits in the main [README](../README.md)). Any HTTP client works too: every example here uses `curl`.

## Not available yet

S3 storage.
