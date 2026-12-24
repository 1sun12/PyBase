# Backups

A backup is one zip file with both databases (`data.db` and `auxiliary.db`) and the `storage` folder with the uploaded files. Backups are kept in `pb_data/backups`, and are never part of another backup.

**A backup contains everything:** password hashes, the secrets of your settings, and the keys that login tokens are signed with. Whoever has the file can log in as anyone. Store it as safely as the server itself, and keep a copy on another machine.

All endpoints require a **superuser** token: guests get 401, and other records get 403. A download needs a file token instead.

## Make a backup

```http
POST /api/backups
```

```sh
curl -X POST http://127.0.0.1:8090/api/backups \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "before_upgrade.zip"}'
```

Answers 204 once the backup is complete, which can take minutes if you have a lot of data. A proxy may give up earlier; the backup is still finished then.

- `name` may have lowercase letters, digits, `_` and `-`, ends with `.zip` and has at most 150 characters. A name that exists is refused. Without a name, it's made from the app's name and the time in UTC, such as `pb_backup_acme_20260131120000.zip`.
- Other requests can read and save while a backup is made. It has the state from its start: records that are saved later aren't in it, and files that are deleted later still are.
- Only one backup is made at a time. A second request gets 400.
- It needs free disk space for a second copy of the databases and for the zip file. If that could leave less than 200 MB, the backup is refused, because records can't be saved on a full disk. If it fails, nothing is left behind, and the reason is in the answer and in the log.

From Python, for example in a [scheduled job](Jobs.md), use `app.backups.create()` or `app.backups.create("name.zip")`. It returns the name.

## Make backups on a schedule

Set a [schedule](Jobs.md#schedules) in the [settings](Settings.md). This one makes a backup every night at 02:00 UTC, and keeps the last 7:

```sh
curl -X PATCH http://127.0.0.1:8090/api/settings \
  -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"backups": {"cron": "0 2 * * *", "cronMaxKeep": 7}}'
```

- Their names start with `@auto_pb_backup_`. Only these are ever deleted by the schedule, and only after a new one has been made. Backups that you make yourself stay.
- With `cronMaxKeep` `0`, all of them are kept.
- An empty `cron` turns the schedule off. The backups that exist stay.
- They only run while the server runs. A time that passes while it's down isn't made up.
- **If one fails**, for example because the disk is full, every superuser gets an email, provided that [email is set up](Email.md#set-up-smtp). The reason is also in the [logs](Settings.md#logs), with the level `8` and starting with `the scheduled backup failed`. No old backup is deleted then.
- They stay on the same disk as the data, so copy them to another machine.

## List the backups

```http
GET /api/backups
```

```json
[{"key":"before_upgrade.zip","size":151893,"modified":"2026-01-31 12:00:00.123Z"}]
```

A zip file that you copy into `pb_data/backups` yourself is listed too, if its name follows the rule above.

## Download a backup

```http
GET /api/backups/{key}?token=FILE_TOKEN
```

A browser sends no `Authorization` header with a link, so this needs a [file token](Files.md#protected-files) of a superuser, which is valid for a few minutes:

```sh
FILE_TOKEN=$(curl -s -X POST http://127.0.0.1:8090/api/files/token -H "Authorization: $TOKEN" | sed 's/.*"token":"\([^"]*\)".*/\1/')
curl -o before_upgrade.zip "http://127.0.0.1:8090/api/backups/before_upgrade.zip?token=$FILE_TOKEN"
```

Without a valid one, the answer is 403. An unknown key is a 404.

## Upload a backup

```http
POST /api/backups/upload
```

```sh
curl -X POST http://127.0.0.1:8090/api/backups/upload -H "Authorization: $TOKEN" -F "file=@before_upgrade.zip"
```

Answers 204. The body is `multipart/form-data`, the name of the file follows the rule above, and the content must be a zip file. PyBase has no size limit here, but your proxy may have one, such as `client_max_body_size` in nginx. The file first goes to the system's folder for temporary files (`TMPDIR`), so that needs room too.

## Delete a backup

```http
DELETE /api/backups/{key}
```

Answers 204, or 400 if there is no such backup or it's in use.

## Restore a backup

```http
POST /api/backups/{key}/restore
```

```sh
curl -X POST http://127.0.0.1:8090/api/backups/before_upgrade.zip/restore -H "Authorization: $TOKEN"
```

**This replaces all records, settings, accounts and files with those of the backup.** To be able to go back, make a backup first. Everything saved after the restored backup was made is lost.

1. PyBase unpacks and checks the backup while it goes on working. A bad one gets 400, with the reason in `message`, and nothing changes: a broken zip file or database, a missing `data.db`, entries that lead outside the data folder, or too little disk space.
2. It answers 204, finishes the open requests, exchanges the data and starts again. It keeps its process id, so systemd and Docker don't notice. Requests in the few seconds until then can fail. What they save goes to the old data.
3. If it can't start with the restored data, it brings the old data back and starts with that. The reason is in the [logs](Settings.md#logs) with the level `8`, starting with `the backup wasn't restored`. This also covers a crash or a power cut in between, at the next start.

So a 204 means that the backup was good, not that the restart is over. Ask `GET /api/health` until it answers, and then check your data.

- **People may have to log in again.** Passwords, accounts and token keys are those of the backup, also yours. Logins made after the backup may stop working.
- [Migrations](Migrations.md) that the backup doesn't have yet run at the restart.
- The files in `pb_data/backups` stay. If a backup has no logs, the current ones stay too.
- It needs free disk space for the unpacked backup, next to the current data.
- It works for `pybase serve` and `app.start()`, but not on Windows, and not if `storage` is a link or a disk of its own. These get 400, so restore by hand.

## Restore by hand

1. Stop the server.
2. Move `data.db`, `auxiliary.db`, any files next to them that end in `-wal` or `-shm`, and `storage` out of `pb_data`. Keep them until the restored data works.
3. Unpack the zip file into `pb_data`: `unzip before_upgrade.zip -d pb_data`
4. Start the server.
