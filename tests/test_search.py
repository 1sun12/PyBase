"""Filter, sort and pagination, executed against a real SQLite table."""

import sqlite3

import pytest

from pybase.tools.dbx import SelectQuery, time_limit
from pybase.tools.search.fexpr import FexprError
from pybase.tools.search.filter import FilterError, build_filter
from pybase.tools.search.provider import Provider, SearchError, SimpleFieldResolver

ROWS = [
    ("a", "Alpha", 1, '{"x": 1}', ""),
    ("b", "beta", 2, '{"x": 2}', None),
    ("c", "Gamma 50%", 3, "[1, 2]", "z"),
    ("d", "", 4, "null", "z"),
]


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE t (id TEXT, title TEXT, n NUMERIC, data JSON, tag TEXT)")
    c.executemany("INSERT INTO t VALUES (?, ?, ?, ?, ?)", ROWS)
    yield c
    c.close()


resolver = SimpleFieldResolver("id", "title", "n", "data", r"data\..*", "tag")


def ids(conn, text, params=None):
    q = SelectQuery("t").and_where(build_filter(text, resolver, params))
    q.order_by.append("[[id]] ASC")
    return [r["id"] for r in q.all(conn)]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("n > 2", ["c", "d"]),
        ("n >= 2 && n < 4", ["b", "c"]),
        ("n = 1 || n = 4", ["a", "d"]),
        ("(n = 1 || n = 2) && title ~ 'eta'", ["b"]),
        ("title ~ 'ALP'", ["a"]),  # LIKE is case-insensitive for ASCII
        ("title ~ 'Gamma%'", ["c"]),  # an unescaped % means the pattern is used as is (prefix match)
        ("title ~ '50%'", []),
        ("title ~ 'a_p'", []),  # _ is escaped when there is no %
        ("title !~ 'a'", ["d"]),
        ("title = ''", ["d"]),
        ("tag = ''", ["a", "b"]),  # NULL and '' are equal
        ("tag != ''", ["c", "d"]),
        ("tag = null", ["a", "b"]),
        ("data.x = 2", ["b"]),
        ("id = 'a' // a comment", ["a"]),
        ("true = true && n = 3", ["c"]),
        ("@now > '2000-01-01'", ["a", "b", "c", "d"]),
        ("strftime('%Y', '2024-05-01') = '2024'", ["a", "b", "c", "d"]),
    ],
)
def test_filters(conn, text, expected):
    assert ids(conn, text) == expected


@pytest.mark.parametrize(
    "attack",
    [
        "x' OR 1=1 --",
        "a\" || 1=1 || \"",
        "'; DROP TABLE t; --",
        "{:x}",
        "a` = `a",
    ],
)
def test_values_are_always_bound(conn, attack):
    assert ids(conn, "title = {:v}", {"v": attack}) == []
    assert ids(conn, f"title = {__import__('json').dumps(attack)}") == []
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 4


def test_identifiers_cannot_inject(conn):
    for bad in ["title` OR 1=1", "title;DROP", "@x.y"]:
        with pytest.raises((FilterError, FexprError, SearchError)):
            build_filter(f"{bad} = 1", resolver)


def test_placeholders(conn):
    assert ids(conn, "n = {:n} || title = {:t}", {"n": 1, "t": "beta"}) == ["a", "b"]
    assert ids(conn, "tag = {:v}", {"v": None}) == ["a", "b"]


@pytest.mark.parametrize("text", ["", "n >", "n == 1", "(n = 1", "nope = 1", "unknownFn(1) = 1"])
def test_invalid_filters(text):
    with pytest.raises((FilterError, FexprError, SearchError)):
        build_filter(text, resolver)


def test_expression_limit():
    build_filter(" && ".join(["n = 1"] * 200), resolver)
    with pytest.raises(FilterError, match="limit"):
        build_filter(" && ".join(["n = 1"] * 201), resolver)


def run(conn, **query):
    rows, meta = Provider(resolver, SelectQuery("t")).parse({k: str(v) for k, v in query.items()}).exec(conn)
    return [r["id"] for r in rows], meta


def test_provider(conn):
    assert run(conn, sort="-n", perPage=2) == (["d", "c"], {"page": 1, "perPage": 2, "totalItems": 4, "totalPages": 2})
    assert run(conn, sort="-n", perPage=2, page=2)[0] == ["b", "a"]
    assert run(conn, filter="n > 1", sort="title", skipTotal=1)[1]["totalItems"] == -1
    assert run(conn, perPage=5000)[1]["perPage"] == 1000
    assert run(conn, perPage=0, page=-3)[1] | {} == {"page": 1, "perPage": 30, "totalItems": 4, "totalPages": 1}
    assert run(conn, sort="@rowid")[0] == ["a", "b", "c", "d"]
    assert len(run(conn, sort="@random")[0]) == 4


@pytest.mark.parametrize(
    "query",
    [{"page": "x"}, {"skipTotal": "maybe"}, {"sort": "nope"}, {"sort": ",".join(["n"] * 9)}, {"filter": "n = 1" + " " * 3500}],
)
def test_provider_errors(conn, query):
    with pytest.raises((SearchError, FilterError, FexprError)):
        Provider(resolver, SelectQuery("t")).parse(query).exec(conn)


def test_a_nested_time_limit_keeps_the_outer_one():
    conn = sqlite3.connect(":memory:")
    slow = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 1e8) SELECT count(*) FROM c"
    with time_limit(conn, 0.2):
        with time_limit(conn, 30):  # a list query inside a batch
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                conn.execute(slow)
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):  # the outer limit is back
            conn.execute(slow)
    assert conn.execute("SELECT 1").fetchone() == (1,)  # and gone after the block
