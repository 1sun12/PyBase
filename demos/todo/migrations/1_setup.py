"""The collections, the login for the dashboard, and a flat of three with their lists."""

PEOPLE = {"Ann": "#d2382c", "Ben": "#1f6fb2", "Chloe": "#2f7d4a"}
LISTS = {
    "Groceries": (["Ann", "Ben", "Chloe"], [
        ("Oat milk", ""), ("Eggs, the big box", ""), ("Dishwasher tablets", ""), ("Something for Sunday dinner", ""),
        ("Bread", "Ben"), ("Coffee, not the decaf again", "Chloe"), ("Bin bags", "Ann"),
    ]),
    "Flat": (["Ann", "Ben", "Chloe"], [
        ("Call the landlord about the boiler", ""), ("Descale the kettle", ""), ("Find out whose bike that is", ""),
        ("Pay the electricity bill", "Ann"), ("Fix the hallway light", "Ben"),
    ]),
    "Chloe’s birthday": (["Ann", "Ben"], [  # Chloe isn't a member, so she can't see this one
        ("Order the cake", ""), ("Tell everyone 7 pm, not 8", ""), ("Hide the present", "Ben"),
    ]),
}  # fmt: skip


def up(app):
    member, of_list = "members.id ?= @request.auth.id", "list.members.id ?= @request.auth.id"
    app.import_collections([
        {
            "name": "users", "viewRule": '@request.auth.id != ""',  # to show each other's names; emails stay hidden
            "fields": [{"name": "color", "type": "text", "pattern": "^#[0-9a-f]{6}$"}],
        },
        {
            "name": "lists", "id": "pbc_lists",
            "listRule": member, "viewRule": member,
            "fields": [
                {"name": "name", "type": "text", "required": True, "max": 60, "presentable": True},
                {"name": "members", "type": "relation", "collectionId": "_pb_users_auth_", "required": True, "maxSelect": 20},
                {"name": "created", "type": "autodate", "onCreate": True},
            ],
        },
        {
            "name": "items",
            "listRule": of_list, "viewRule": of_list, "createRule": of_list, "deleteRule": of_list,
            "updateRule": f"{of_list} && @request.body.list:changed = false",
            "fields": [
                {"name": "list", "type": "relation", "collectionId": "pbc_lists", "required": True, "cascadeDelete": True},
                {"name": "text", "type": "text", "required": True, "max": 200, "presentable": True},
                {"name": "done", "type": "bool"},
                {"name": "done_by", "type": "relation", "collectionId": "_pb_users_auth_"},  # set in main.py
                {"name": "created", "type": "autodate", "onCreate": True},
            ],
        },
    ])  # fmt: skip
    app.save_settings({"meta": {"appName": "Fridge Door"}})
    # these logins are for this demo only
    app.records("_superusers").create({"email": "admin@demo", "password": "pybase123"})
    ids = {
        name: app.records("users").create({"email": f"{name.lower()}@demo", "password": "pybase123", "name": name, "color": color}).id
        for name, color in PEOPLE.items()
    }
    for name, (members, items) in LISTS.items():
        a_list = app.records("lists").create({"name": name, "members": [ids[m] for m in members]})
        for text, done_by in items:
            app.records("items").create({"list": a_list.id, "text": text, "done": bool(done_by), "done_by": ids.get(done_by, "")})
