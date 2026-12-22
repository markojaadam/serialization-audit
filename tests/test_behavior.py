import json
import os
import subprocess
import sys
import threading
from collections import OrderedDict, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from serialization_audit import AuditReport, LimitExceeded, audit, tuple_as_list


def pair(before: Any, after: Any, **kwargs: Any) -> AuditReport:
    return audit(before, dumps=lambda _: None, loads=lambda _: after, **kwargs)


def kinds(report: AuditReport) -> list[str]:
    return [f.kind for f in report.findings]


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@pytest.mark.parametrize("empty", [{}, [], (), set(), frozenset(), "", None])
def test_empty_input(empty: Any) -> None:
    report = pair(empty, empty)
    assert (report.status, report.nodes, report.total_findings) == ("ok", 1, 0)


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (1, 1.0, ["type_changed"]),
        (True, 1, ["type_changed"]),
        (1, 2, ["value_changed"]),
        (1, 2.0, ["precision_lost"]),
        (0.0, -0.0, ["precision_lost"]),
        (0.1, 0.2, ["precision_lost"]),
        (float("nan"), float("nan"), []),
        (float("nan"), Decimal("NaN"), ["type_changed"]),
        (float("nan"), 1, ["precision_lost"]),
        (float("inf"), Decimal("Infinity"), ["type_changed"]),
        (Fraction(1, 2), 0.5, ["type_changed"]),
        (Fraction(1, 3), 1 / 3, ["precision_lost"]),
        (Decimal("1E+999999999"), 1, ["precision_lost"]),
        (Decimal("1.0"), Decimal("1.00"), []),
        (Decimal("0"), Decimal("-0"), ["value_changed"]),
        (Decimal("sNaN"), Decimal("sNaN"), []),
        (Decimal("NaN"), Decimal("sNaN"), ["value_changed"]),
        (1j, 2j, ["value_changed"]),
        ("a", "b", ["value_changed"]),
        ("1", 1, ["type_changed"]),
        (date(2026, 1, 1), datetime(2026, 1, 1), ["type_changed"]),
        (datetime(2026, 1, 1), datetime(2026, 1, 2), ["value_changed"]),
        (datetime(2026, 1, 1), datetime(2026, 1, 1, tzinfo=UTC), ["timezone_changed"]),
        (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC), ["value_changed"]),
        (time(1, tzinfo=UTC), time(1), ["timezone_lost"]),
        (
            time(1, tzinfo=UTC),
            time(2, tzinfo=timezone(timedelta(hours=1))),
            ["timezone_changed"],
        ),
        ({"a": 1}, [1], ["type_changed"]),
        ([1, 2], {1, 2}, ["type_changed"]),
        ([1, 1], {1}, ["type_changed", "value_changed"]),
        ({1}, [1.0], ["type_changed", "value_changed"]),
        ({(1, 2)}, {(1, 2)}, []),
        ((1, 2), [1], ["type_changed", "length_changed"]),
    ],
)
def test_classification(before: Any, after: Any, expected: list[str]) -> None:
    assert kinds(pair(before, after)) == expected


def test_ambiguous_local_time_uses_offset() -> None:
    zone = ZoneInfo("Europe/Budapest")
    first = datetime(2026, 10, 25, 2, 30, tzinfo=zone)
    assert kinds(pair(first, first.replace(fold=1))) == ["value_changed"]
    fixed = first.astimezone(timezone(first.utcoffset() or timedelta()))
    assert kinds(pair(first, fixed)) == []


def test_dropped_zone_without_fixed_offset() -> None:
    zoned = time(1, tzinfo=ZoneInfo("Europe/Budapest"))
    naive = time(1)
    assert kinds(pair(zoned, naive)) == ["timezone_lost"]
    assert kinds(pair(naive, zoned)) == ["timezone_changed"]
    assert kinds(pair(zoned, zoned)) == []
    assert kinds(pair({zoned}, {naive})) == ["value_changed"]
    assert kinds(pair({zoned: 0}, {naive: 0})) == ["missing_key", "added_key"]


def test_defaultdict_factory() -> None:
    before = defaultdict(list, a=1)
    for factory in (None, int):
        assert kinds(pair(before, defaultdict(factory, a=1))) == ["value_changed"]
    for factory in (list, lambda: 0, partial(int, "1")):
        same = defaultdict(factory, a=1)
        report = audit(same, dumps=lambda x: x, loads=lambda x: x)
        assert report.status == "ok"
    assert pair(defaultdict(partial(int, "1")), defaultdict(partial(int, "1"))).status == "ok"


def test_include_values_large_value_with_set_is_deterministic() -> None:
    data = [{"b", "c", "a"}, *range(20_000)]
    assert pair(data, 0, include_values=True).findings[0].before.startswith("[{'a', 'b', 'c'}, 0")  # type: ignore[union-attr]


def test_dataclass_to_dict_compares_fields() -> None:
    report = audit(Point(1, 2), dumps=lambda p: json.dumps(asdict(p)), loads=json.loads)
    assert kinds(report) == ["type_changed"]
    assert [f.path for f in pair(Point(1, 2), Point(1, 3)).findings] == ["$.y"]


def test_paths() -> None:
    before = {"name": 0, "a b": 0, 1: 0, (1, 2): 0, "\ud800": 0, object(): 0}
    report = pair(before, {})
    assert [f.path for f in report.findings] == [
        "$.name",
        "$['a b']",
        "$[1]",
        "$[(1, 2)]",
        "$['\\ud800']",
        "$[<object>]",
    ]
    report.to_json().encode("utf-8")


def test_key_matching_is_type_strict_first() -> None:
    assert kinds(pair({1: "a", "1": "b"}, {"1": "b"})) == ["missing_key"]
    assert kinds(pair({True: 0}, {1: 0})) == ["missing_key", "added_key"]
    assert kinds(pair({float("nan"): 0}, {float("nan"): 0})) == []
    assert kinds(pair({"a": 1, "b": 2}, OrderedDict(b=2, a=1))) == ["type_changed"]


def test_tuple_as_list_does_not_hide_other_losses() -> None:
    assert kinds(pair((1, 2), [1], equivalences=[tuple_as_list])) == [
        "type_changed",
        "length_changed",
    ]
    report = pair({1: (2,)}, {"1": [3]}, equivalences=[tuple_as_list])
    assert kinds(report) == ["key_type_changed", "value_changed"]


def test_equivalence_suppresses_node_but_not_children() -> None:
    seen: list[str] = []

    def accept_types(path: str, before: Any, after: Any) -> bool:
        seen.append(path)
        return type(before) is not type(after)

    report = pair(((1, "a"),), [[1, "b"]], equivalences=[accept_types])
    assert seen == ["$", "$[0]", "$[0][1]"]
    assert kinds(report) == ["value_changed"]
    assert report.suppressed == 2


def test_equivalence_exception_propagates() -> None:
    def broken(path: str, before: Any, after: Any) -> bool:
        raise KeyError("boom")

    with pytest.raises(KeyError):
        pair(1, 2, equivalences=[broken])


def test_include_values() -> None:
    finding = pair("a" * 200, {"z", "y"}, include_values=True).findings[0]
    assert finding.before == "'" + "a" * 79
    assert finding.after == "{'y', 'z'}"
    hidden = pair(object(), 1, include_values=True).findings[0]
    assert hidden.before == "<object>"


def test_include_values_nested_sets_and_hidden_fields() -> None:
    @dataclass
    class Box:
        shown: set[str]
        hidden: str = field(default="secret", repr=False)

    finding = pair([Box({"b", "a"})], 0, include_values=True).findings[0]
    assert finding.before == "[Box(shown={'a', 'b'})]"


def test_loads_error() -> None:
    report = audit([1], dumps=json.dumps, loads=lambda _: json.loads("{"))
    assert report.status == "loads_error"
    assert report.findings[0].after_type == "JSONDecodeError"
    silent = audit([1], dumps=json.dumps, loads=lambda _: json.loads("{"), max_findings=0)
    assert (silent.findings, silent.total_findings, silent.truncated) == ((), 1, True)


def test_base_exception_is_not_caught() -> None:
    def stop(_: Any) -> Any:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        audit(1, dumps=stop, loads=stop)


def test_uncopyable_input_is_passed_as_is() -> None:
    lock = threading.Lock()
    received: list[Any] = []
    audit([lock], dumps=received.append, loads=lambda _: [lock])
    assert received[0][0] is lock


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"dumps": 1}, TypeError),
        ({"loads": None}, TypeError),
        ({"equivalences": [1]}, TypeError),
        ({"include_values": 1}, TypeError),
        ({"max_depth": True}, TypeError),
        ({"max_depth": -1}, ValueError),
        ({"max_nodes": 0}, ValueError),
        ({"max_findings": -1}, ValueError),
    ],
)
def test_invalid_arguments(kwargs: dict[str, Any], error: type[Exception]) -> None:
    arguments: dict[str, Any] = {"dumps": pytest.fail, "loads": pytest.fail, **kwargs}
    with pytest.raises(error):
        audit(1, **arguments)


def test_limits_apply_to_round_trip_output_in_sets() -> None:
    with pytest.raises(LimitExceeded):
        pair({1}, [1] * 10, max_nodes=5)


def test_wide_dict_within_limits_is_comparable() -> None:
    data = {str(i): i for i in range(50)}
    assert pair(data, dict(data), max_nodes=51).status == "ok"


def test_very_deep_input() -> None:
    deep: list[Any] = []
    for _ in range(5000):
        deep = [deep]
    assert pair(deep, deep, max_depth=6000).status == "ok"
    with pytest.raises(LimitExceeded):
        pair({1}, [deep], max_depth=6000)


def test_cycle_through_set_member() -> None:
    @dataclass(eq=False)
    class Node:
        links: list[Any]

    node = Node([])
    group = {node}
    node.links.append(group)
    assert pair(group, None).status == "unsupported"


def test_report_is_independent_of_hash_seed() -> None:
    code = (
        "from serialization_audit import audit\n"
        "d = {'s': {'a', 'b', 'c', 'd'}, frozenset('abcd'): [frozenset('wxyz')]}\n"
        "r = audit(d, dumps=lambda x: None, loads=lambda x: {'s': 0}, include_values=True)\n"
        "print(r.to_json())\n"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }
    assert len(outputs) == 1


def test_readme_quickstart() -> None:
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    code = readme.split("```python\n", 1)[1].split("```", 1)[0]
    exec(compile(code, "README.md", "exec"), {})
