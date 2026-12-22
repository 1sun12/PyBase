"""``CREATE INDEX`` parsing and rebuilding."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["Index", "IndexColumn", "find_single_column_unique_index", "parse_index", "split"]

_INDEX = re.compile(
    r"(?i)\s*create\s+(unique\s+)?\s*index\s*(if\s+not\s+exists\s+)?(\S*)\s+on\s+(\S*)\s*\(([\s\S]*?)\)(?:\s+where\s+([\s\S]*?))?\s*$"
)
_COLUMN = re.compile(r"(?i)^([\s\S]+?)(?:\s+collate\s+([\w]+))?(?:\s+(asc|desc))?\s*$")
_TRIM = "`\"'[]\r\n\t\f\v "


def split(text: str, sep: str) -> list[str] | None:
    """``tokenizer.ScanAll``: split on ``sep`` outside parentheses and quotes, dropping blanks.

    Returns None for unbalanced parentheses or quotes.
    """
    tokens, buf, depth, quote, prev = [], [], 0, "", ""
    for ch in text + "\0":
        end = ch == "\0"
        if not end and prev != "\\":
            if ch == "(" and not quote:
                depth += 1
            elif ch == ")" and depth and not quote:
                depth -= 1
            elif ch in "'\"`":
                quote = "" if quote == ch else (ch if not quote else quote)
        if end or (ch == sep and not depth and not quote):
            if not end or buf:
                if depth or quote:
                    return None
                token = "".join(buf).strip()
                if token:
                    tokens.append(token)
            buf = []
            continue
        prev = ch
        buf.append(ch)
    return tokens


@dataclass
class IndexColumn:
    name: str
    collate: str = ""
    sort: str = ""


@dataclass
class Index:
    unique: bool = False
    optional: bool = False
    schema_name: str = ""
    index_name: str = ""
    table_name: str = ""
    columns: list[IndexColumn] = field(default_factory=list)
    where: str = ""

    def is_valid(self) -> bool:
        # a backtick would end the quoted name, and what follows would be SQL
        return bool(self.index_name and self.table_name and self.columns) and "`" not in self.schema_name + self.index_name

    def build(self) -> str:
        """Normalized SQL. "" when the index isn't valid."""
        if not self.is_valid():
            return ""
        sql = "CREATE " + ("UNIQUE " if self.unique else "") + "INDEX " + ("IF NOT EXISTS " if self.optional else "")
        if self.schema_name:
            sql += f"`{self.schema_name}`."
        sql += f"`{self.index_name}` ON `{self.table_name}` ("
        cols = []
        for c in self.columns:
            name = c.name.strip()
            if not name:
                continue
            col = name if ("(" in c.name or " " in c.name) else f"`{name}`"
            cols.append(col + (f" COLLATE {c.collate}" if c.collate else "") + (f" {c.sort.upper()}" if c.sort else ""))
        sql += ("\n  " + ",\n  ".join(cols) + "\n") if len(self.columns) > 1 else "".join(cols)
        sql += ")"
        return sql + (f" WHERE {self.where}" if self.where else "")


def parse_index(sql: str) -> Index:
    """Parse a ``CREATE INDEX`` statement. Unparsable input gives an invalid (empty) Index."""
    m = _INDEX.search(sql)
    if not m:
        return Index()
    idx = Index(unique=bool((m[1] or "").strip()), optional=bool((m[2] or "").strip()))
    parts = split(m[3], ".") or []
    if len(parts) == 1:
        idx.index_name = parts[0].strip(_TRIM)
    elif len(parts) == 2:
        idx.schema_name, idx.index_name = parts[0].strip(_TRIM), parts[1].strip(_TRIM)
    idx.table_name = m[4].strip(_TRIM)
    raw = split(m[5], ",") or []
    for col in raw:
        cm = _COLUMN.search(col)
        name = cm[1].strip(_TRIM) if cm else ""
        if name:
            idx.columns.append(IndexColumn(name, (cm[2] or "").strip(), (cm[3] or "").upper()))  # pyright: ignore[reportOptionalSubscript]
    if len(raw) != len(idx.columns):
        idx.columns = []  # any bad column invalidates the index
    idx.where = (m[6] or "").strip()
    return idx


def find_single_column_unique_index(indexes: list[str], column: str) -> Index | None:
    for sql in indexes:
        idx = parse_index(sql)
        if idx.unique and len(idx.columns) == 1 and idx.columns[0].name.lower() == column.lower():
            return idx
    return None
