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
- It needs free disk space for a second copy of the databases and for the zip file. If it fails, nothing is left behind, and the reason is in the answer and in the log.

From Python, for example in a [scheduled job](Jobs.md), use `app.backups.create()` or `app.backups.create("name.zip")`. It returns the name.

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

## Restore

1. Stop the server.
2. Move `data.db`, `auxiliary.db`, any files next to them that end in `-wal` or `-shm`, and `storage` out of `pb_data`. Keep them until the restored data works.
3. Unpack the zip file into `pb_data`: `unzip before_upgrade.zip -d pb_data`
4. Start the server.
