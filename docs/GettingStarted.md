# Getting started

This page takes you from nothing to a small app: posts that anyone can read, and that logged-in users can write. It takes about ten minutes. You need Python 3.12 or newer, `curl` and `jq`.

## 1. Install and start

```sh
pip install git+https://github.com/1sun12/PyBase
mkdir myapp && cd myapp
pybase superuser upsert admin@example.com a-long-password
pybase serve
```

The server runs at `http://127.0.0.1:8090`. All data is in the new `pb_data` folder. Leave the server running, and open a second terminal for the later steps:

```sh
API=http://127.0.0.1:8090/api
JSON="Content-Type: application/json"
```

A **superuser** may do everything and manages the app. **Users** are the people who use your app, and only get what your rules allow.

## 2. Create a collection

A collection is a table with rules. This one has a title, a text and an author.

Open the [dashboard](Dashboard.md) at `http://127.0.0.1:8090/_/`, log in as the superuser and choose "New collection". Its name is `posts`. Then use "Add field" three times:

| Name | Type | Options |
|---|---|---|
| `title` | text | Required, longest length 200 |
| `body` | editor | |
| `author` | relation | Required, links to records of `users` |

`created` and `updated` are there already. Now set the API rules. Copy the filters as they are:

| Rule | Set it to | What it means |
|---|---|---|
| Who can list records | Everyone | Also without a login |
| Who can view a record | Everyone | Also without a login |
| Who can create records | `@request.auth.id != "" && author = @request.auth.id` | Logged-in users, and only with themselves as the author |
| Who can change records | `author = @request.auth.id && @request.body.author:changed = false` | The author, who can't hand the post to someone else |
| Who can delete records | `author = @request.auth.id` | The author |

Choose "Create collection".

**A rule that you don't set allows only superusers.** So a new collection is closed until you open it. More about rules: [Overview](Overview.md#api-rules) and [Filters](Filters.md).

## 3. Or do the same with `curl`

Skip this if you have just used the dashboard.

```sh
ADMIN=$(curl -s -X POST $API/collections/_superusers/auth-with-password -H "$JSON" \
  -d '{"identity": "admin@example.com", "password": "a-long-password"}' | jq -r .token)
```

`$ADMIN` now holds a token that is valid for a day. Send it in the `Authorization` header.

Now create the collection:

```sh
curl -s -X POST $API/collections -H "Authorization: $ADMIN" -H "$JSON" -d '{
  "name": "posts",
  "listRule": "",
  "viewRule": "",
  "createRule": "@request.auth.id != \"\" && author = @request.auth.id",
  "updateRule": "author = @request.auth.id && @request.body.author:changed = false",
  "deleteRule": "author = @request.auth.id",
  "fields": [
    { "name": "title", "type": "text", "required": true, "max": 200 },
    { "name": "body", "type": "editor" },
    { "name": "author", "type": "relation", "collectionId": "_pb_users_auth_", "required": true },
    { "name": "created", "type": "autodate", "onCreate": true },
    { "name": "updated", "type": "autodate", "onCreate": true, "onUpdate": true }
  ]
}' | jq '{id, name}'
```

## 4. Sign up and write a post

The built-in `users` collection lets anyone sign up:

```sh
curl -s -X POST $API/collections/users/records -H "$JSON" \
  -d '{"email": "ann@example.com", "password": "anns-password", "passwordConfirm": "anns-password", "name": "Ann"}' | jq '{id, name}'

LOGIN=$(curl -s -X POST $API/collections/users/auth-with-password -H "$JSON" \
  -d '{"identity": "ann@example.com", "password": "anns-password"}')
TOKEN=$(echo $LOGIN | jq -r .token)
ANN=$(echo $LOGIN | jq -r .record.id)

curl -s -X POST $API/collections/posts/records -H "Authorization: $TOKEN" -H "$JSON" \
  -d "{\"title\": \"Hello\", \"body\": \"<p>My first post</p>\", \"author\": \"$ANN\"}" | jq '{id, title, created}'
```

Without the token, the same request is refused with 400, because the create rule doesn't match.

## 5. Read it back

```sh
curl -s "$API/collections/posts/records?sort=-created&perPage=10" | jq '.items[].title'

curl -s -G "$API/collections/posts/records" --data-urlencode 'filter=title ~ "hello"' | jq .totalItems
```

`expand=author` would add the author's record. It stays empty here, because the `viewRule` of `users` only lets people see themselves.

## 6. Use it from a web page

PyBase speaks the API of an existing project, so that project's official JavaScript SDK works with it unchanged. The [README](../README.md#credits) says which one. With it, the steps above become:

```js
const client = new Client("http://127.0.0.1:8090");
await client.collection("users").authWithPassword("ann@example.com", "anns-password");
const post = await client.collection("posts").create({ title: "Hi", author: client.authStore.record.id });
await client.collection("posts").subscribe("*", (e) => console.log(e.action, e.record.title));
```

## 7. Add your own logic

Stop the server, put this in `main.py` next to `pb_data`, and run `pybase serve` again:

```python
from pybase import PyBase

app = PyBase()


@app.on_record_create("posts")
def tidy_title(e):
    e.record.set("title", e.record.get("title").strip().capitalize())
    e.next()
```

Every new post now gets a tidy title, however it's created. [Python](Python.md) shows what else is possible.

## Where to go next

- [Collections](Collections.md): all field types and options
- [Files](Files.md), [Realtime](Realtime.md), [Views](Views.md) and [Batch](Batch.md)
- [Auth](Auth.md), [Email](Email.md) and [OAuth2](OAuth2.md): more ways to log in
- [Running PyBase](Running.md): before you put it on a server
