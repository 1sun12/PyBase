"""The server for Fridge Door, a shared to-do list. The app itself is in todo.py."""

from pathlib import Path

from pybase import PyBase

HERE = Path(__file__).parent
app = PyBase(str(HERE / "pb_data"), str(HERE / "migrations"))


@app.on_record_create_request("items")
@app.on_record_update_request("items")
def who_did_it(e):
    if e.auth is not None and e.auth.collection["name"] == "users":  # not an admin in the dashboard
        e.record.set("done_by", e.auth.id if e.record.get("done") else "")  # whatever the client sent
    e.next()


if __name__ == "__main__":
    app.start("127.0.0.1:8093")
