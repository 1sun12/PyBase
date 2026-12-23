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

A migration can change records and settings, for example with `app.save_settings({"meta": {"appName": "My app"}})`. It can't create or change collections yet. Do that over the [API](Collections.md) first, and never with SQL.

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
