"""Deterministic rendering and type-tagged identity of caller values."""

from __future__ import annotations

import dataclasses
import re
from collections import Counter
from collections.abc import Hashable, Iterable
from datetime import datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

from ._models import LimitExceeded

_ADDRESS = re.compile(r" at 0x[0-9A-Fa-f]+>")
_RENDER_BUDGET = 10_000
_SETS = (set, frozenset)


def is_dataclass_instance(value: object) -> bool:
    return dataclasses.is_dataclass(value) and not isinstance(value, type)


def field_items(value: Any) -> list[tuple[str, Any]]:
    """Return the set fields of a dataclass instance in declaration order."""
    return [
        (field.name, getattr(value, field.name))
        for field in dataclasses.fields(value)
        if hasattr(value, field.name)
    ]


def _children(value: Any) -> Iterable[Any]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield item
    elif isinstance(value, (list, tuple, set, frozenset)):
        yield from value
    elif is_dataclass_instance(value):
        for _, item in field_items(value):
            yield item


def _contains_set(value: Any) -> bool:
    seen: set[int] = set()
    stack = [value]
    while stack and len(seen) < _RENDER_BUDGET:
        item = stack.pop()
        if isinstance(item, _SETS):
            return True
        if id(item) not in seen:
            seen.add(id(item))
            stack.extend(_children(item))
    return False


def _render(value: Any, active: set[int], budget: list[int]) -> str:
    """Like ``repr``, but with sorted set members."""
    budget[0] -= 1
    if budget[0] < 0 or id(value) in active:
        return "..."
    active.add(id(value))

    def sub(item: Any) -> str:
        return _render(item, active, budget)

    name = type(value).__name__
    if isinstance(value, dict):
        text = "{" + ", ".join(f"{sub(k)}: {sub(v)}" for k, v in value.items()) + "}"
        plain: type = dict
    elif isinstance(value, list):
        text, plain = "[" + ", ".join(map(sub, value)) + "]", list
    elif isinstance(value, tuple):
        comma = "," if len(value) == 1 else ""
        text, plain = "(" + ", ".join(map(sub, value)) + comma + ")", tuple
    elif isinstance(value, _SETS):
        text, plain = "{" + ", ".join(sorted(map(sub, value))) + "}", set
    elif is_dataclass_instance(value):
        shown = {field.name for field in dataclasses.fields(value) if field.repr}
        body = ", ".join(f"{k}={sub(v)}" for k, v in field_items(value) if k in shown)
        text, plain = f"{name}({body})", type(value)
    else:
        text, plain = repr(value), type(value)
    active.discard(id(value))
    return text if type(value) is plain else f"{name}({text})"


def safe_repr(value: Any) -> str:
    """Deterministic ``repr``; the type name if that is impossible."""
    fallback = f"<{type(value).__name__}>"
    try:
        text = _render(value, set(), [_RENDER_BUDGET]) if _contains_set(value) else repr(value)
        text.encode("utf-8")
    except Exception:
        return fallback
    if not isinstance(value, (str, bytes, bytearray)) and _ADDRESS.search(text):
        return fallback
    return text


def aware_parts(value: datetime | time) -> tuple[timedelta, timedelta] | None:
    """Return ``(instant, offset)`` for an aware value, ``None`` for a naive one."""
    offset = value.utcoffset()
    if offset is None:
        return None
    if isinstance(value, datetime):
        wall = value.replace(tzinfo=None) - datetime.min
    else:
        wall = timedelta(
            hours=value.hour,
            minutes=value.minute,
            seconds=value.second,
            microseconds=value.microsecond,
        )
    return wall - offset, offset


def _decimal_token(value: Decimal) -> Hashable:
    if value.is_nan():
        return ("nan", value.is_snan())
    if value.is_infinite():
        return str(value)
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    text = "".join(map(str, digits)).rstrip("0")
    if not text:
        return (sign, "0", 0)
    return (sign, text, exponent + len(digits) - len(text))


class Tokenizer:
    """Build hashable, type-tagged stand-ins for values, within the audit limits."""

    def __init__(self, max_depth: int, max_nodes: int) -> None:
        self._max_depth = max_depth
        self._remaining = max_nodes
        self._active: set[int] = set()

    def token(self, value: Any, depth: int = 0) -> tuple[object, ...]:
        if depth > self._max_depth:
            raise LimitExceeded("max_depth exceeded")
        self._remaining -= 1
        if self._remaining < 0:
            raise LimitExceeded("max_nodes exceeded")
        if id(value) in self._active:
            return ("cycle", id(value))
        self._active.add(id(value))
        try:
            return (type(value), self._body(value, depth + 1))
        except RecursionError:
            raise LimitExceeded("structure too deep for the recursion limit") from None
        finally:
            self._active.discard(id(value))

    def bag(self, values: Iterable[Any], depth: int = 0) -> frozenset[tuple[Hashable, int]]:
        """Multiset of tokens."""
        return frozenset(Counter([self.token(item, depth) for item in values]).items())

    def _body(self, value: Any, depth: int) -> Hashable:
        if value is None or isinstance(value, (bool, int, str, bytes, Fraction)):
            return value
        if isinstance(value, float):
            return float.hex(value)
        if isinstance(value, complex):
            return (float.hex(value.real), float.hex(value.imag))
        if isinstance(value, Decimal):
            return _decimal_token(value)
        if isinstance(value, (datetime, time)):
            return aware_parts(value) or value.replace(tzinfo=None)
        if isinstance(value, dict):
            pairs = [(self.token(k, depth), self.token(v, depth)) for k, v in value.items()]
            return frozenset(Counter(pairs).items())
        if isinstance(value, (list, tuple)):
            return tuple(self.token(item, depth) for item in value)
        if isinstance(value, _SETS):
            return self.bag(value, depth)
        if is_dataclass_instance(value):
            return tuple((k, self.token(v, depth)) for k, v in field_items(value))
        try:
            hash(value)
        except Exception:
            return ("id", id(value))
        return value  # type: ignore[no-any-return]
