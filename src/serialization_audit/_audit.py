"""Input traversal and round-trip comparison."""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from datetime import datetime, time
from decimal import Decimal
from fractions import Fraction
from typing import Any

from ._models import AuditReport, Finding, Kind, LimitExceeded, Status
from ._values import (
    Tokenizer,
    aware_parts,
    field_items,
    is_dataclass_instance,
    safe_repr,
)

Equivalence = Callable[[str, Any, Any], bool]

_REPR_LIMIT = 80
_NUMBERS = (int, float, complex, Decimal, Fraction)
_ABSENT: Any = object()


def tuple_as_list(path: str, before: Any, after: Any) -> bool:
    """Accept a plain tuple that came back as a plain list of the same length."""
    return type(before) is tuple and type(after) is list and len(before) == len(after)


def _key_path(path: str, key: Any) -> str:
    if type(key) is str:
        return f"{path}.{key}" if key.isidentifier() else f"{path}[{key!r}]"
    return f"{path}[{safe_repr(key)}]"


class _Collector:
    def __init__(self, include_values: bool, max_findings: int) -> None:
        self.include_values = include_values
        self.max_findings = max_findings
        self.findings: list[Finding] = []
        self.total = 0
        self.suppressed = 0

    def add(self, path: str, kind: Kind, before: Any = _ABSENT, after: Any = _ABSENT) -> None:
        self.total += 1
        if len(self.findings) >= self.max_findings:
            return
        self.findings.append(
            Finding(
                path,
                kind,
                None if before is _ABSENT else type(before).__name__,
                None if after is _ABSENT else type(after).__name__,
                self._value(before),
                self._value(after),
            )
        )

    def add_error(self, kind: Kind, error: Exception) -> None:
        self.total += 1
        if self.max_findings:
            self.findings.append(Finding("$", kind, None, type(error).__name__))

    def _value(self, value: Any) -> str | None:
        if not self.include_values or value is _ABSENT:
            return None
        return safe_repr(value)[:_REPR_LIMIT]

    def report(self, status: Status, nodes: int) -> AuditReport:
        return AuditReport(
            status,
            tuple(self.findings),
            self.total,
            self.total > len(self.findings),
            self.suppressed,
            nodes,
        )


def _scan(data: Any, max_depth: int, max_nodes: int, out: _Collector) -> tuple[int, bool]:
    """Enforce limits and find cycles; return ``(nodes, has_cycle)``."""
    active: set[int] = set()
    # (value, path, depth); a path of None marks leaving a container.
    stack: list[tuple[Any, str | None, int]] = [(data, "$", 0)]
    nodes = 0
    while stack:
        value, path, depth = stack.pop()
        if path is None:
            active.discard(id(value))
            continue
        if id(value) in active:
            out.add(path, "cycle", value)
            return nodes, True
        if depth > max_depth:
            raise LimitExceeded("max_depth exceeded")
        nodes += 1
        if nodes > max_nodes:
            raise LimitExceeded("max_nodes exceeded")
        is_container = isinstance(value, (dict, list, tuple, set, frozenset))
        if not (is_container or is_dataclass_instance(value)):
            continue
        # Refuse oversized containers before sorting or queueing their children.
        if is_container and nodes + len(value) > max_nodes:
            raise LimitExceeded("max_nodes exceeded")
        children: list[tuple[str, Any]]
        if isinstance(value, dict):
            children = [(_key_path(path, k), v) for k, v in value.items()]
        elif is_container:
            items: Any = value
            if isinstance(value, (set, frozenset)):
                items = sorted(value, key=lambda e: (type(e).__name__, safe_repr(e)))
            children = [(f"{path}[{i}]", item) for i, item in enumerate(items)]
        else:
            children = [(_key_path(path, k), v) for k, v in field_items(value)]
        active.add(id(value))
        stack.append((value, None, depth))
        stack.extend((child, child_path, depth + 1) for child_path, child in reversed(children))
    return nodes, False


def _is_number(value: Any) -> bool:
    return isinstance(value, _NUMBERS) and not isinstance(value, bool)


def _is_nan(value: Any) -> bool:
    if isinstance(value, Decimal):
        return value.is_nan()
    return bool(value != value)


def _numbers(before: Any, after: Any, tokens: Tokenizer) -> Kind | None:
    if type(before) is type(after):
        if tokens.token(before) == tokens.token(after):
            return None
        return "precision_lost" if isinstance(before, float) else "value_changed"
    nan_before, nan_after = _is_nan(before), _is_nan(after)
    if nan_before or nan_after:
        return "type_changed" if nan_before and nan_after else "precision_lost"
    # Python compares int, float, Decimal and Fraction exactly, like Fraction(a) == Fraction(b),
    # without materialising huge integers for large Decimal exponents.
    return "type_changed" if before == after else "precision_lost"


def _times(before: datetime | time, after: datetime | time) -> Kind | None:
    old, new = aware_parts(before), aware_parts(after)
    if old is None and new is not None:
        return "timezone_changed"
    if old is not None and new is None:
        return "timezone_lost"
    if old is not None and new is not None:
        if old[0] != new[0]:
            return "value_changed"
        if old[1] != new[1]:
            return "timezone_changed"
    if type(before) is not type(after):
        return "type_changed"
    if old is None:
        # A tzinfo without a fixed offset (ZoneInfo on a ``time``) is ignored by ``==``.
        if before.tzinfo is not None and after.tzinfo is None:
            return "timezone_lost"
        if before.tzinfo is None and after.tzinfo is not None:
            return "timezone_changed"
        if before != after:
            return "value_changed"
    return None


def _equal(before: Any, after: Any) -> bool:
    if before is after:
        return True
    try:
        return bool(before == after)
    except Exception:
        return False


def _factory_changed(before: Any, after: Any) -> bool:
    """Whether a ``defaultdict`` came back with a detectably different ``default_factory``."""
    if not (isinstance(before, defaultdict) and isinstance(after, defaultdict)):
        return False
    old, new = before.default_factory, after.default_factory
    # Only None and classes keep their identity through copies; other callables may not.
    return old is not new and any(f is None or isinstance(f, type) for f in (old, new))


def _shape(value: Any) -> str:
    if isinstance(value, dict) or is_dataclass_instance(value):
        return "mapping"
    if isinstance(value, (list, tuple)):
        return "sequence"
    if isinstance(value, (set, frozenset)):
        return "set"
    return "leaf"


class _Comparer:
    def __init__(
        self,
        out: _Collector,
        equivalences: tuple[Equivalence, ...],
        max_depth: int,
        max_nodes: int,
    ) -> None:
        self.out = out
        self.equivalences = equivalences
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        # Tasks are processed last-in, first-out; push them in reverse order.
        self.stack: list[tuple[str, Any, Any]] = []

    def _tokens(self) -> Tokenizer:
        return Tokenizer(self.max_depth, self.max_nodes)

    def run(self, before: Any, after: Any) -> None:
        self.stack.append(("$", before, after))
        while self.stack:
            path, old, new = self.stack.pop()
            if old is _ABSENT:
                self.out.add(path, "added_key", after=new)
            elif new is _ABSENT:
                self.out.add(path, "missing_key", before=old)
            elif isinstance(old, _KeyChange):
                self.out.add(path, "key_type_changed", old.before, old.after)
            else:
                self._node(path, old, new)

    def _node(self, path: str, before: Any, after: Any) -> None:
        kinds: list[Kind] = []
        children: list[tuple[str, Any, Any]] = []
        shape, other = _shape(before), _shape(after)
        if _is_number(before) and _is_number(after):
            kind = _numbers(before, after, self._tokens())
            kinds += [kind] if kind else []
        elif any(isinstance(before, t) and isinstance(after, t) for t in (datetime, time)):
            kind = _times(before, after)
            kinds += [kind] if kind else []
        else:
            if type(before) is not type(after):
                kinds.append("type_changed")
            if shape == other == "mapping":
                if _factory_changed(before, after):
                    kinds.append("value_changed")
                children = self._mapping(path, before, after)
            elif shape == other == "sequence":
                if len(before) != len(after):
                    kinds.append("length_changed")
                children = [
                    (f"{path}[{i}]", a, b)
                    for i, (a, b) in enumerate(zip(before, after, strict=False))
                ]
            elif "set" in (shape, other) and {shape, other} <= {"set", "sequence"}:
                if self._tokens().bag(before) != self._tokens().bag(after):
                    kinds.append("value_changed")
            elif shape == "leaf" and not kinds and not _equal(before, after):
                kinds.append("value_changed")
        if kinds:
            if any(accept(path, before, after) is True for accept in self.equivalences):
                self.out.suppressed += 1
            else:
                for kind in kinds:
                    self.out.add(path, kind, before, after)
        self.stack.extend(reversed(children))

    def _mapping(self, path: str, before: Any, after: Any) -> list[tuple[str, Any, Any]]:
        old = list(before.items()) if isinstance(before, dict) else field_items(before)
        new = list(after.items()) if isinstance(after, dict) else field_items(after)
        by_token: dict[Hashable, list[int]] = {}
        for index, (key, _) in enumerate(new):
            by_token.setdefault(self._tokens().token(key), []).append(index)
        match: dict[int, int] = {}
        for index, (key, _) in enumerate(old):
            candidates = by_token.get(self._tokens().token(key))
            if candidates:
                match[index] = candidates.pop(0)

        used = set(match.values())
        by_text: dict[str, list[int]] = {}
        for index, (key, _) in enumerate(new):
            if index not in used and (text := _text(key)) is not None:
                by_text.setdefault(text, []).append(index)
        retyped: set[int] = set()
        for index, (key, _) in enumerate(old):
            if index in match or (text := _text(key)) is None:
                continue
            candidates = by_text.get(text, [])
            for position, candidate in enumerate(candidates):
                if type(new[candidate][0]) is not type(key):
                    match[index] = candidates.pop(position)
                    used.add(candidate)
                    retyped.add(index)
                    break

        children: list[tuple[str, Any, Any]] = []
        for index, (key, value) in enumerate(old):
            child = _key_path(path, key)
            if index not in match:
                children.append((child, value, _ABSENT))
                continue
            new_key, new_value = new[match[index]]
            if index in retyped:
                children.append((child, _KeyChange(key, new_key), None))
            children.append((child, value, new_value))
        children.extend(
            (_key_path(path, key), _ABSENT, value)
            for index, (key, value) in enumerate(new)
            if index not in used
        )
        return children


class _KeyChange:
    def __init__(self, before: Any, after: Any) -> None:
        self.before = before
        self.after = after


def _text(key: Any) -> str | None:
    try:
        return str(key)
    except Exception:
        return None


def _check_int(name: str, value: object, minimum: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be an int")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")


def audit(
    data: Any,
    *,
    dumps: Callable[[Any], Any],
    loads: Callable[[Any], Any],
    equivalences: Sequence[Equivalence] = (),
    include_values: bool = False,
    max_depth: int = 100,
    max_nodes: int = 100_000,
    max_findings: int = 100,
) -> AuditReport:
    """Round-trip ``data`` through ``loads(dumps(copy))`` and classify what changed."""
    if not callable(dumps) or not callable(loads):
        raise TypeError("dumps and loads must be callable")
    if not isinstance(include_values, bool):
        raise TypeError("include_values must be a bool")
    _check_int("max_depth", max_depth, 0)
    _check_int("max_nodes", max_nodes, 1)
    _check_int("max_findings", max_findings, 0)
    accepted = tuple(equivalences)
    if not all(callable(item) for item in accepted):
        raise TypeError("equivalences must be callables")

    out = _Collector(include_values, max_findings)
    nodes, cyclic = _scan(data, max_depth, max_nodes, out)
    if cyclic:
        return out.report("unsupported", nodes)
    try:
        payload = copy.deepcopy(data)
    except Exception:
        payload = data
    try:
        encoded = dumps(payload)
    except Exception as error:
        out.add_error("dumps_error", error)
        return out.report("dumps_error", nodes)
    try:
        decoded = loads(encoded)
    except Exception as error:
        out.add_error("loads_error", error)
        return out.report("loads_error", nodes)
    _Comparer(out, accepted, max_depth, max_nodes).run(data, decoded)
    return out.report("differences" if out.total else "ok", nodes)
