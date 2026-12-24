"""Filter expression scanner and parser, a port of github.com/ganigeorgiev/fexpr v0.6.0.

``parse("a = 1 && (b ~ 'x' || c ?= d)")`` returns a list of ``ExprGroup``. A group's
``item`` is either an ``Expr`` or a nested list of groups. Errors raise ``FexprError``.

Unlike the original, a bracket is only accepted where a comparison may start. The original reads
``a = (b = 1)`` as ``b = 1`` and ``a = 1 (b = 2)`` as ``a = 1 && b = 2``, so a mistyped rule could let everyone in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["Expr", "ExprGroup", "FexprError", "Token", "parse", "scan_all"]

SIGNS = {"=", "!=", "~", "!~", "<", "<=", ">", ">=", "?=", "?!=", "?~", "?!~", "?<", "?<=", "?>", "?>="}
JOINS = {"&&", "||"}
MAX_FUNC_DEPTH = 3


class FexprError(ValueError):
    pass


@dataclass
class Token:
    type: str  # eof, whitespace, join, sign, identifier, function, number, text, group, comment
    literal: str
    meta: list[Token] = field(default_factory=list)  # function arguments


@dataclass
class Expr:
    left: Token
    op: str
    right: Token


@dataclass
class ExprGroup:
    join: str
    item: Expr | list[ExprGroup]


def _is_ws(ch: str) -> bool:
    return ch in " \t\n"


def _is_letter(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _is_ident_start(ch: str) -> bool:
    return _is_letter(ch) or ch in "@_#"


def _valid_identifier(lit: str) -> bool:
    return len(lit) > 0 and lit[-1] not in ".:" and (len(lit) != 1 or lit[0] not in "@_#")


class Scanner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def read(self) -> str:
        if self.pos >= len(self.text):
            self.pos = len(self.text) + 1  # past the end, so unread after eof is a no-op
            return ""
        ch = self.text[self.pos]
        self.pos += 1
        return ch

    def unread(self) -> None:
        if self.pos <= len(self.text):
            self.pos -= 1

    def scan(self) -> Token:
        ch = self.read()
        if ch == "":
            return Token("eof", "")
        self.unread()
        if _is_ws(ch):
            return self._while("whitespace", _is_ws)
        if ch == "(":
            return self.scan_group()
        if _is_ident_start(ch):
            return self.scan_identifier(MAX_FUNC_DEPTH)
        if ch == "-" or _is_digit(ch):
            return self.scan_number()
        if ch in "'\"":
            return self.scan_text(False)
        if ch in "=?!><~":
            tok = self._while("sign", lambda c: c in "=?!><~")
            if tok.literal not in SIGNS:
                raise FexprError(f"invalid sign operator {tok.literal!r}")
            return tok
        if ch in "&|":
            tok = self._while("join", lambda c: c in "&|")
            if tok.literal not in JOINS:
                raise FexprError(f"invalid join operator {tok.literal!r}")
            return tok
        if ch == "/":
            return self.scan_comment()
        self.read()
        raise FexprError(f"unexpected character {ch!r}")

    def _while(self, type: str, pred: Any) -> Token:
        buf = []
        while True:
            ch = self.read()
            if ch == "" or not pred(ch):
                if ch:
                    self.unread()
                break
            buf.append(ch)
        return Token(type, "".join(buf))

    def scan_number(self) -> Token:
        buf: list[str] = []
        had_dot = False
        while True:
            ch = self.read()
            if ch == "":
                break
            if not _is_digit(ch) and (ch != "-" or buf) and (ch != "." or had_dot):
                self.unread()
                break
            buf.append(ch)
            had_dot = had_dot or ch == "."
        lit = "".join(buf)
        if lit == "-" or lit.startswith(".") or lit.endswith("."):
            raise FexprError(f"invalid number {lit!r}")
        return Token("number", lit)

    def scan_text(self, preserve_quotes: bool) -> Token:
        first = self.read()
        buf = [first] if preserve_quotes else []
        escape = closed = False
        while True:
            ch = self.read()
            if ch == "":
                break
            if escape:
                escape = False
                if preserve_quotes:
                    buf.append(ch)
                else:
                    buf.append({"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}.get(ch, "\\" + ch))
            elif ch == "\\":
                escape = True
                if preserve_quotes:
                    buf.append(ch)
            elif ch == first:
                closed = True
                if preserve_quotes:
                    buf.append(ch)
                break
            else:
                buf.append(ch)
        lit = "".join(buf)
        if not closed:
            raise FexprError(f"invalid quoted text {(lit if preserve_quotes else first + lit)!r}")
        return Token("text", lit)

    def scan_comment(self) -> Token:
        if self.read() != "/" or self.read() != "/":
            raise FexprError("invalid comment")
        buf = []
        while True:
            ch = self.read()
            if ch in ("", "\n"):
                break
            buf.append(ch)
        return Token("comment", "".join(buf).strip())

    def scan_identifier(self, depth: int) -> Token:
        buf = [self.read()]
        while True:
            ch = self.read()
            if ch == "":
                break
            if ch == "(":
                name = "".join(buf)
                if depth <= 0:
                    raise FexprError(f"max nested function arguments reached (max: {MAX_FUNC_DEPTH})")
                if not _valid_identifier(name):
                    raise FexprError(f"invalid function name {name!r}")
                self.unread()
                return self.scan_function_args(name, depth)
            if not (_is_letter(ch) or _is_digit(ch) or ch in ".:_"):
                self.unread()
                break
            buf.append(ch)
        lit = "".join(buf)
        if not _valid_identifier(lit):
            raise FexprError(f"invalid identifier {lit!r}")
        return Token("identifier", lit)

    def scan_group(self) -> Token:
        self.read()  # "("
        buf: list[str] = []
        open_groups = 1
        while True:
            ch = self.read()
            if ch == "":
                break
            if ch == "(":
                open_groups += 1
                buf.append(ch)
            elif ch in "'\"":
                self.unread()
                buf.append(self.scan_text(True).literal)
            elif ch == ")":
                open_groups -= 1
                if open_groups <= 0:
                    break
                buf.append(ch)
            else:
                buf.append(ch)
        if open_groups > 0:
            raise FexprError(f"invalid formatted group - missing {open_groups} closing bracket(s)")
        return Token("group", "".join(buf))

    def scan_function_args(self, name: str, depth: int) -> Token:
        args: list[Token] = []
        self.read()  # "("
        expect_comma = False
        while True:
            ch = self.read()
            if ch == "":
                raise FexprError(f"invalid or incomplete function {name!r} (expected ')')")
            if ch == ")":
                return Token("function", name, args)
            if _is_ws(ch):
                continue
            if ch == "/":
                self.unread()
                self.scan_comment()
                continue
            if ch == ",":
                if not expect_comma:
                    raise FexprError(f"unexpected comma in function {name!r}")
                expect_comma = False
                continue
            if expect_comma:
                raise FexprError(f"expected comma after the last argument in function {name!r}")
            self.unread()
            if _is_ident_start(ch):
                args.append(self.scan_identifier(depth - 1))
            elif ch == "-" or _is_digit(ch):
                args.append(self.scan_number())
            elif ch in "'\"":
                args.append(self.scan_text(False))
            else:
                raise FexprError(f"unsupported argument character {ch!r} in function {name!r}")
            expect_comma = True


def scan_all(text: str) -> list[Token]:
    s, out = Scanner(text), []
    while (t := s.scan()).type != "eof":
        out.append(t)
    return out


_OPERANDS = ("identifier", "text", "number", "function")


def parse(text: str) -> list[ExprGroup]:
    """Parse a filter expression. Empty input raises "empty filter expression"."""
    result: list[ExprGroup] = []
    scanner = Scanner(text)
    step, join = "before", "&&"
    left: Token | None = None
    op = ""
    while True:
        t = scanner.scan()
        if t.type == "eof":
            break
        if t.type in ("whitespace", "comment"):
            continue
        if t.type == "group":
            if step == "join":
                raise FexprError(f"expected && or || before the bracket ({t.literal})")
            if step != "before":
                raise FexprError(f"a comparison isn't finished before the bracket ({t.literal}): brackets can only hold whole comparisons")
            group = parse(t.literal)
            if group:
                result.append(ExprGroup(join, group))
            step = "join"
            continue
        if step == "before":
            if t.type not in _OPERANDS:
                raise FexprError(f"expected left operand (identifier, function, text or number), got {t.literal!r} ({t.type})")
            left, step = t, "sign"
        elif step == "sign":
            if t.type != "sign":
                raise FexprError(f"expected a sign operator, got {t.literal!r} ({t.type})")
            op, step = t.literal, "after"
        elif step == "after":
            if t.type not in _OPERANDS:
                raise FexprError(f"expected right operand (identifier, function text or number), got {t.literal!r} ({t.type})")
            result.append(ExprGroup(join, Expr(left, op, t)))  # type: ignore[arg-type]
            step = "join"
        else:
            if t.type != "join":
                raise FexprError(f"expected && or ||, got {t.literal!r} ({t.type})")
            join, step = ("||" if t.literal == "||" else "&&"), "before"
    if step != "join":
        if not result and left is None:
            raise FexprError("empty filter expression")
        raise FexprError("invalid or incomplete filter expression")
    return result
