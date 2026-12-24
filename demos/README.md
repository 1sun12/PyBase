# Demos

Three small apps that use PyBase as their backend. Each one starts with a single command and brings its own sample data.

You need [uv](https://docs.astral.sh/uv/) and a copy of this repository. Run the commands from its top folder.

| | Start it | Then open |
|---|---|---|
| [Fall Line](#fall-line-a-game), a game | `uv run --frozen demos/game/main.py` | http://127.0.0.1:8091 |
| [Plot 14](#plot-14-a-blog), a blog | `uv run --frozen demos/blog/main.py` | http://127.0.0.1:8092 |
| [Fridge Door](#fridge-door-a-to-do-list-for-the-desktop), a to-do list | `uv run --frozen demos/todo/main.py` | the desktop app, see below |

**The dashboard** of each demo is at the same address with `/_/` at the end, for example http://127.0.0.1:8091/_/. Log in as `admin@demo` with the password `pybase123`.

> These logins are for demonstration only. Everyone can read them here, so the demos only listen on your own computer. Don't put one on a server without changing them.

To start over with fresh sample data, stop the demo and delete its `pb_data` folder.

## Fall Line, a game

![Four skiers between the flags of a slalom, next to a list of the best times](game/screenshot.png)

Ski between the flags with the arrow keys. Without a backend, your best time would stay in your browser. With PyBase:

- Everyone shares one leaderboard, and a new time appears on it while you watch. Open the game in two windows to see it.
- You race the three best runs. Each run is stored with its path.
- The server works out the time itself and refuses a run that nobody can have skied. That's one hook in [`main.py`](game/main.py).

## Plot 14, a blog

![The front page of the blog, with drawings of leeks, beans and garlic](blog/screenshot.png)

Without a backend, it would be a folder of pages that nobody can answer. With PyBase:

- The dashboard is the editor. Open `posts`, write, add a picture, and the post is online.
- A post without a date is a draft. One with a date in the future appears at that time. There's one of each in the sample data.
- Readers can comment, and new comments appear without reloading. A hook refuses links.
- Pictures are resized on the server, and [`main.py`](blog/main.py) renders the pages and an RSS feed.

## Fridge Door, a to-do list for the desktop

![The groceries list, with items that Ben, Chloe and Ann ticked off](todo/screenshot.png)

Start the server from the table above. Then open the app twice, each in its own terminal, and choose "Log in":

```sh
uv run demos/todo/todo.py ann@demo
```

```sh
uv run demos/todo/todo.py ben@demo
```

The first start downloads Qt, about 80 MB. Click an item to tick it off, or use the arrow keys and Space. Delete removes it.

Without a backend, the list would sit in a file on one computer. With PyBase:

- Everyone in the flat has the same lists. What Ben ticks off is ticked off in Ann's window at the same moment.
- Each person logs in and sees only their own lists. Log in as `chloe@demo`, and the list for Chloe's birthday isn't there. The rules for that are in [`migrations/1_setup.py`](todo/migrations/1_setup.py).
- The server notes who ticked something off, so nobody can do it in someone else's name.

The password is `pybase123` for all three.

## Fonts

The fonts are Barlow Condensed, Vollkorn and Archivo, under the SIL Open Font License. Its text is next to the font files.
