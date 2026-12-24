"""Pattern search in linear time, for patterns and values that come from outside.

``re`` backtracks, so some patterns take exponential time. This follows all paths at once instead.
``re`` still parses the pattern and tests the single characters, so the syntax stays the same.
"""

from __future__ import annotations

import re
from functools import lru_cache
from re import _compiler, _constants, _parser  # pyright: ignore[reportAttributeAccessIssue]
from typing import Any

__all__ = ["compile_pattern", "search"]

MAX_SIZE = 2000  # parts of a pattern, with repeats written out: a check takes at most this many steps per character
_ACCEPT = 0

# A test for one character or position (None: always passes), and the states that follow it.
type State = tuple[re.Pattern[str] | None, list[int]]


@lru_cache(maxsize=256)
def compile_pattern(pattern: str) -> tuple[list[State], int]:
    """The states of the pattern and its first one. Raises ``re.error`` for a pattern that can't be checked in linear time."""
    tree = _parser.parse(pattern)
    states: list[State] = [(None, [])]
    size = 0

    def add(test: re.Pattern[str] | None, *targets: int) -> int:
        states.append((test, list(targets)))
        return len(states) - 1

    def sequence(items: Any, then: int, flags: int) -> int:
        for op, arg in reversed(list(items)):
            then = part(op, arg, then, flags)
        return then

    def part(op: Any, arg: Any, then: int, flags: int) -> int:
        nonlocal size
        size += 1
        if size > MAX_SIZE:
            raise re.error("the pattern is too large")
        if op is _constants.SUBPATTERN:
            _, on, off, items = arg
            return sequence(items, then, _compiler._combine_flags(flags, on, off))
        if op is _constants.BRANCH:
            return add(None, *[sequence(items, then, flags) for items in arg[1]])
        if op in (_constants.MAX_REPEAT, _constants.MIN_REPEAT):
            low, high, items = arg
            if not len(items):  # repeating nothing is nothing, but it would never reach MAX_SIZE
                return then
            if high is _constants.MAXREPEAT:
                loop = add(None, then)
                first = sequence(items, loop, flags)
                states[loop][1].append(first)
                then, low = (first, low - 1) if low else (loop, 0)
            else:
                end = then
                for _ in range(high - low):
                    then = add(None, end, sequence(items, then, flags))
            for _ in range(low):
                then = sequence(items, then, flags)
            return then
        if op is _constants.AT:
            if arg is _constants.AT_END and not flags & re.MULTILINE:
                arg = _constants.AT_END_STRING  # "$" is the very end: Python's also matches before a final line break
        elif op not in (_constants.LITERAL, _constants.NOT_LITERAL, _constants.IN, _constants.ANY):
            raise re.error("lookarounds, backreferences, atomic groups and possessive repeats aren't supported")
        return add(_compiler.compile(_parser.SubPattern(_parser.State(), [(op, arg)]), flags), then)

    return states, sequence(tree, _ACCEPT, tree.state.flags)


def search(pattern: str, value: str) -> bool:
    """Whether the pattern matches anywhere in the value."""
    states, start = compile_pattern(pattern)
    current: set[int] = set()
    for pos in range(len(value) + 1):
        todo, seen, following = [start, *current], set[int](), set[int]()
        while todo:
            state = todo.pop()
            if state == _ACCEPT:
                return True
            if state in seen:
                continue
            seen.add(state)
            test, targets = states[state]
            if test is None:
                todo += targets
            elif m := test.match(value, pos):
                if m.end() == pos:
                    todo += targets
                else:
                    following.update(targets)
        current = following
    return False
