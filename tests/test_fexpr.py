"""fexpr parser tests: the upstream v0.6.0 table (tests/fexpr_cases.py), compared via Go's %v output."""

import pytest

from fexpr_cases import CASES
from pybase.tools.search.fexpr import Expr, FexprError, Token, parse


def go(v):
    """Format like Go's fmt %v for the fexpr structs."""
    if isinstance(v, list):
        return "[" + " ".join(go(x) for x in v) + "]"
    if isinstance(v, Token):
        meta = go(v.meta) if v.type == "function" else "<nil>"
        return f"{{{meta} {v.type} {v.literal}}}"
    if isinstance(v, Expr):
        return f"{{{go(v.left)} {v.op} {go(v.right)}}}"
    return f"{{{go(v.item)} {v.join}}}"


@pytest.mark.parametrize("text, expect_error, expected", CASES)
def test_upstream_cases(text, expect_error, expected):
    try:
        result, error = parse(text), False
    except FexprError:
        result, error = [], True
    assert error == expect_error
    assert go(result) == expected


@pytest.mark.parametrize("text", [
    "a = (b = 1)", "'a' (b = 1)", "a = 1 (b = 2)", "(a = 1) (b = 2)", "(a = 1)(b = 2)", "a = 1 && b != (c = 2)",
    "c = 3 || a = // x\n(b = 1)", "(a = (b = 1))", "a = ((b = 1))",
])
def test_a_bracket_only_stands_where_a_comparison_may_start(text):
    with pytest.raises(FexprError, match="before the bracket"):
        parse(text)


def test_brackets_after_a_join_still_work():
    assert go(parse("a = 1 && (b = 2 || (c = 3))")) == go(parse("a=1&&(b=2||(c=3))"))
    assert len(parse("(a = 1) || (b = 2)")) == 2
