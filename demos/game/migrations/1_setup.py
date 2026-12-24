"""The collection, the login for the dashboard, and a few runs to race against."""

import json
from pathlib import Path


def up(app):
    app.import_collections([{
        "name": "runs",
        "listRule": "", "viewRule": "", "createRule": "",  # anyone may play; nobody may change a run
        "fields": [
            {"name": "name", "type": "text", "required": True, "max": 16, "presentable": True},
            {"name": "time", "type": "number"},  # seconds, set by the hook in main.py
            {"name": "ticks", "type": "number", "required": True, "onlyInt": True, "min": 1, "max": 18000},
            {"name": "missed", "type": "number", "onlyInt": True, "min": 0, "max": 22},
            {"name": "path", "type": "json", "required": True, "maxSize": 100000},
            {"name": "created", "type": "autodate", "onCreate": True},
        ],
        "indexes": ["CREATE INDEX `idx_runs_time` ON `runs` (`time`)"],
    }])  # fmt: skip
    app.save_settings({"meta": {"appName": "Fall Line"}})
    app.records("_superusers").create({"email": "admin@demo", "password": "pybase123"})  # for this demo only
    for run in json.loads((Path(__file__).parent.parent / "sample_runs.json").read_text(encoding="utf-8")):
        app.records("runs").create(run)
