# Migrations

A migration is a Python file that changes the data once on every server: fill a new field, correct old records, change a setting. You write it on your computer and ship it with your app, and each server runs it when it starts.

## Write one

```sh
pybase migrate create add_status
```

This writes `migrations/<time>_add_status.py`. Fill in the two functions:

```python
def up(app):
    posts = app.records("posts")
    for post in posts.all("status = ''"):
        posts.update(post.id, {"status": "draft"})


# Undoes up(). Delete this function if that isn't possible.
def down(app):
    posts = app.records("posts")
    for post in posts.all("status = 'draft'"):
        posts.update(post.id, {"status": ""})
```

`app` is the same as in your [app file](Python.md#records). Saving records runs the usual checks and your hooks. To change many records quickly and without hooks, use SQL:

```python
def up(app):
    with app.db.write() as tx:
        tx.execute("UPDATE posts SET status = 'draft' WHERE status = ''")
```

A migration can change records and settings, for example with `app.save_settings({"meta": {"appName": "My app"}})`. To create or change collections, use a [snapshot](#copy-the-collections) or `app.import_collections(...)`, and never SQL.

## Copy the collections

To bring the collections of another server in line with your computer, write them into a migration file:

```sh
pybase migrate collections
```

This writes `migrations/<time>_collections_snapshot.py` with your collections, their fields, indexes, rules and options as they are now. Ship it like any other file. Here it counts as run already, so it doesn't undo what you change later. Each other server imports it when it starts, in the same way as [`PUT /api/collections/import`](Collections.md#import-collections).

- **Nothing is deleted.** Collections and fields that aren't in the file stay. To delete them too, change the call in the file to `app.import_collections(COLLECTIONS, delete_missing=True)`, and read what the [import](Collections.md#import-collections) says about it first.
- **No secrets and no records.** Token secrets and OAuth2 providers aren't in the file, so each server keeps its own. A new auth collection gets new secrets. Set up its OAuth2 providers on each server.
- **No system collections.** `_superusers` and the other system collections stay as they are on each server, including two-step login for superusers.
- **It's a copy of one moment.** A later change needs a new file. Check your rules before you commit the file: it has them all.
- It has no `down`, because an import can't be undone. `pybase migrate down` refuses to pass it, so make a [backup](Running.md#backups) first.

## Run them

`pybase serve` runs the new files before it accepts requests. `pybase migrate up` does the same without starting the server.

- Files run in the order of their names, which start with the time they were made. A file that arrives later runs too, even if its name comes before others that already ran.
- Each file runs once per data folder. PyBase remembers its name, so don't rename or change a file that has run somewhere. Write a new one.
- Files that start with `_` are left out, so you can keep shared code in one.
- Stop the server before you run `pybase migrate up` or `down`. A running server doesn't notice changed settings, and its clients get no realtime events.

**Make a [backup](Running.md#backups) first** if a migration changes data that you can't replace.

## When one fails

Each file runs in one transaction. If it raises an error, all its changes to the database are rolled back, the files after it don't run, and the server doesn't start. The message names the file:

```
Error: migrations/1767225600_add_status.py failed, and its changes were rolled back: KeyError('status')
```

Correct the file and start again. The files before it stay applied.

Only the database is rolled back. An email that was sent, or a call to another service, can't be taken back.

If the message says that the file **was applied, but a hook failed after that**, its changes are saved. An after-success hook of your app raised the error. Correct the hook, and the next start goes on with the files that are left.

## Undo

```sh
pybase migrate down      # the last file that ran
pybase migrate down 3    # the last three, newest first
```

If one of them has no `down`, or its file is gone, nothing is undone. PyBase's own changes to the database can't be undone.

The next start runs an undone file again, so remove or correct it first.

## Another folder

The folder is `migrations` in the folder you start PyBase from. Without it, nothing changes. To use another one:

```python
app = PyBase(migrations_dir="changes")
```
