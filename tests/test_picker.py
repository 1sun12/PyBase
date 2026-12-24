"""``?fields=`` and its ``excerpt`` modifier."""

import time

import pytest

from pybase.tools.picker import excerpt, pick


@pytest.mark.parametrize("html, expected", [
    ("<p>before <img src=a.png> after</p>", "before after"),
    ("a <input> b <embed src=x> c", "a b c"),
    ("AT&T", "AT&T"), ("a <b>R&D", "a R&D"), ("1 < 2 & 3", "1 < 2 & 3"),
    ("<div>\n            <p>\n        Hello</p></div>", "Hello"),
    ("<p>1</p>\n      <p>2</p>\n      <p>3</p>\n      <p>4</p>", "1 2 3 4"),
    ("a<script>x</script>b<style>y</style>", "ab"),
])  # fmt: skip
def test_excerpt_keeps_the_text(html, expected):
    assert excerpt(html, 12) == expected


def test_excerpt_is_cut():
    assert excerpt("<p>one two three</p>", 7) == "one two"
    assert excerpt("<p>one two three</p>", 7, True) == "one two..."


def test_fields():
    data = {"id": 1, "a": {"b": 2, "c": {"d": 3, "e": 4}}, "x.y": {"z": 5, "w": 6}, "list": [{"k": 1, "l": 2}, {"l": 3}, 7]}
    assert pick(data, "id,a.c.d") == {"id": 1, "a": {"c": {"d": 3}}}
    assert pick(data, "a,a.b") == {"a": data["a"]}  # the whole field counts, not a part of it
    assert pick(data, "*") == data
    assert pick(data, "*,a.b") == data | {"a": {"b": 2}}
    assert pick(data, "x.y.z,list.k") == {"x.y": {"z": 5}, "list": [{"k": 1}, {}, 7]}
    assert pick({"t": "<b>long text</b>", "u": "<i>ab</i>"}, "*:excerpt(4)") == {"t": "long", "u": "ab"}


def test_many_fields_and_records_are_not_slow():
    records = [{f"field{i}": i for i in range(12)} for _ in range(1000)]
    started = time.perf_counter()
    assert pick(records, ",".join(f"other{i}" for i in range(5000)) + ",field3") == [{"field3": 3}] * 1000
    assert time.perf_counter() - started < 2  # 8 seconds when every record is compared with every field
