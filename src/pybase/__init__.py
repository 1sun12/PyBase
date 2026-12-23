"""PyBase: a backend you extend in Python.

    from pybase import PyBase

    app = PyBase()  # data in ./pb_data

    @app.on_record_create("posts")
    def slugify(e):
        e.record.set("slug", e.record.get("title").lower())
        e.next()

    @app.router.get("/api/hello/{name}")
    def hello(e):
        return e.json(200, {"hello": e.request.path_params["name"]})

    if __name__ == "__main__":
        app.start()  # or: pybase serve (which imports ./main.py)
"""

from collections.abc import Iterable
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("pybase-io")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0"

from pybase.apis import new_router  # noqa: E402 - after __version__, which the CLI imports first
from pybase.core.app import App  # noqa: E402

__all__ = ["PyBase", "__version__"]


class PyBase(App):
    """The app plus its HTTP side: ``app.router`` for custom routes, ``app.start()`` to serve."""

    def __init__(self, data_dir: str = "pb_data", migrations_dir: str = "migrations", *, webhook_hosts: Iterable[str] = ()) -> None:
        super().__init__(data_dir, migrations_dir, webhook_hosts=webhook_hosts)
        self.router = new_router()

    def start(self, http: str = "127.0.0.1:8090") -> None:
        from pybase.apis.serve import serve

        serve(self, self.router, http)
