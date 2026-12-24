"""Fall Line, a small ski game. PyBase serves the page, keeps the times and refuses made-up ones."""

import json
from pathlib import Path

from starlette.responses import FileResponse

from pybase import PyBase
from pybase.apis.errors import not_found
from pybase.tools.validation import ValidationError, ValidationErrors

HERE = Path(__file__).parent
TICKS = 60  # the game's steps per second
EVERY = 6  # it notes the skier's position every 6 steps
FINISH = 6450  # where the course ends, as in web/sim.js
TOP_SPEED = 6.5  # per step, a little more than web/sim.js allows

app = PyBase(str(HERE / "pb_data"), str(HERE / "migrations"))


def possible(path, ticks) -> bool:
    """Whether someone can have skied this: [x, y, x, y, ...] from the start to the finish, never too fast."""
    if not isinstance(path, list) or not all(type(n) is int for n in path) or len(path) != 2 * (ticks // EVERY + 1):
        return False
    heights = path[1::2]
    steps = [b - a for a, b in zip(heights, heights[1:], strict=False)]
    return heights[0] == 0 and heights[-1] >= FINISH - EVERY * TOP_SPEED and all(0 <= s <= EVERY * TOP_SPEED + 1 for s in steps)


@app.on_record_create("runs")
def check_run(e):
    run = e.record
    if not possible(json.loads(run.get("path")), int(run.get("ticks"))):
        raise ValidationErrors({"path": ValidationError("validation_impossible_run", "Nobody can ski that.")})
    run.set("time", round(run.get("ticks") / TICKS + 2 * run.get("missed"), 2))  # whatever time the game sent
    e.next()


files = {p.name: p for p in (HERE / "web").iterdir()}


@app.router.get("/")
def index(e):
    return FileResponse(files["index.html"])


@app.router.get("/{name}")
def file(e):
    if e.request.path_params["name"] not in files:
        raise not_found()
    return FileResponse(files[e.request.path_params["name"]])


if __name__ == "__main__":
    app.start("127.0.0.1:8091")
