"""The ``?fields=`` response picker.

``fields=id,title,expand.author.name,description:excerpt(100,true)`` keeps only those keys.
``*`` keeps every key at its level. Lists of objects are picked item by item.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

from pybase.tools.dbutils import split

__all__ = ["PickerError", "excerpt", "pick"]


class PickerError(ValueError):
    pass


_SKIP = {"head", "style", "script", "iframe", "applet", "object", "svg", "picture", "dialog", "template",
         "button", "form", "textarea", "select", "option"}  # fmt: skip
_INLINE = {"a", "abbr", "acronym", "b", "bdo", "big", "br", "button", "cite", "code", "em", "embed", "i", "img", "input", "label", "q", "small",
           "span", "strong", "strike", "sub", "sup", "time"}  # fmt: skip


class _Text(HTMLParser):
    def __init__(self, limit: int) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0
        self.limit = limit
        self.size = 0  # kept while adding: joining the parts each time is quadratic

    def add(self, text: str) -> None:
        text = re.sub(r"\s+", " ", text)  # before it's counted, or the indentation of the HTML uses up the limit
        if not self.parts or self.parts[-1].endswith(" "):
            text = text.lstrip()
        if text:
            self.parts.append(text)
            self.size += len(text)

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in _SKIP:
            self.skip += 1
        elif tag not in _INLINE:
            self.add(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag not in _INLINE:
            self.add(" ")

    def handle_data(self, data: str) -> None:
        if not self.skip and self.size <= self.limit + 2:
            self.add(data)


def excerpt(value: Any, max_length: int, with_ellipsis: bool = False) -> Any:
    """Plain text from HTML, cut to ``max_length`` characters (``excerpt`` modifier)."""
    if not isinstance(value, str):
        return value
    parser = _Text(max_length)
    parser.feed(value)
    parser.close()  # else a text that ends with "AT&T" stays in the parser
    text = "".join(parser.parts).strip()
    if len(text) > max_length:
        text = text[:max_length].strip() + ("..." if with_ellipsis else "")
    return text


def _modifier(raw: str) -> Any:
    tokens = [t for t in re.split(r"[(),\s]+", raw) if t]
    if not tokens:
        raise PickerError(f"missing or invalid modifier {raw!r}")
    name, args = tokens[0], tokens[1:]
    if name != "excerpt":
        raise PickerError(f"missing or invalid modifier {name!r}")
    if not args:
        raise PickerError("max argument is required - expected (max, withEllipsis?)")
    if len(args) > 2:
        raise PickerError("too many arguments - expected (max, withEllipsis?)")
    try:
        max_length = int(args[0])
    except ValueError:
        raise PickerError("max argument must be > 0") from None
    if max_length <= 0:
        raise PickerError("max argument must be > 0")
    ellipsis = len(args) > 1 and args[1].lower() in ("1", "t", "true")
    return lambda v: excerpt(v, max_length, ellipsis)


def _parse(raw: str) -> list[tuple[str, Any]]:
    out = []
    for token in split(raw, ",") or []:
        path, _, mod = token.partition(":")
        out.append((path.strip(), _modifier(mod) if mod else None))
    return out


def _picker(fields: list[tuple[str, Any]]) -> Callable[[Any], Any]:
    """A function that picks ``fields`` from a value."""
    star = next((m or _keep for p, m in fields if p == "*"), None)
    known: dict[str, Callable[[Any], Any] | None] = {}  # what to do with a key: a list of records looks up each name only once

    def find(key: str) -> Callable[[Any], Any] | None:
        matching = [(p, m) for p, m in fields if (p + ".").startswith(key + ".")]
        if not matching:
            return star
        exact = next((m or _keep for p, m in matching if p == key), None)
        return exact or _picker([(p[len(key) + 1 :], m) for p, m in matching])

    def pick_from(data: Any) -> Any:
        if isinstance(data, list):
            return [pick_from(item) for item in data]
        if not isinstance(data, dict):
            return data
        out = {}
        for key, value in data.items():
            if key not in known:
                known[key] = find(key)
            if run := known[key]:
                out[key] = run(value)
        return out

    return pick_from


def _keep(value: Any) -> Any:
    return value


_RESULT_KEYS = {"items", "page", "perPage", "totalItems", "totalPages"}


def pick(data: Any, raw: str) -> Any:
    """Apply a ``fields`` query value. A list result is picked inside ``items`` only."""
    fields = _parse(raw)
    if not fields:
        return data
    if isinstance(data, dict) and set(data) == _RESULT_KEYS:
        return data | {"items": _picker(fields)(data["items"])}
    return _picker(fields)(data)
