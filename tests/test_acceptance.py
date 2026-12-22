import copy
import json
import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from serialization_audit import AuditReport, LimitExceeded, audit, tuple_as_list


def roundtrip(data: Any, **kwargs: Any) -> AuditReport:
    kwargs.setdefault("dumps", json.dumps)
    kwargs.setdefault("loads", json.loads)
    return audit(data, **kwargs)


def constant(result: Any) -> AuditReport | Any:
    return {"dumps": lambda _: None, "loads": lambda _: result}


def kinds(report: AuditReport) -> list[tuple[str, str]]:
    return [(f.path, f.kind) for f in report.findings]


def test_ac01_example() -> None:
    data = {"t": (1, 2), 1: "x"}
    report = roundtrip(data)
    assert report.status == "differences"
    assert kinds(report) == [("$.t", "type_changed"), ("$[1]", "key_type_changed")]
    assert (report.findings[0].before_type, report.findings[0].after_type) == ("tuple", "list")
    assert (report.findings[1].before_type, report.findings[1].after_type) == ("int", "str")
    accepted = roundtrip(data, equivalences=[tuple_as_list])
    assert kinds(accepted) == [("$[1]", "key_type_changed")]
    assert accepted.suppressed == 1


def test_ac02_decimal_precision() -> None:
    report = roundtrip(
        Decimal("0.1000000000000000000001"), dumps=lambda x: json.dumps(x, default=float)
    )
    assert kinds(report) == [("$", "precision_lost")]


def test_ac03_timezone_lost_and_changed() -> None:
    aware = datetime(2026, 1, 1, 12, tzinfo=UTC)
    lost = audit(aware, **constant(aware.replace(tzinfo=None)))
    assert kinds(lost) == [("$", "timezone_lost")]
    shifted = aware.astimezone(timezone(timedelta(hours=2)))
    assert kinds(audit(aware, **constant(shifted))) == [("$", "timezone_changed")]


def test_ac04_nan_cycle_and_unserializable() -> None:
    assert roundtrip([math.nan]).status == "ok"

    cycle: list[Any] = []
    cycle.append(cycle)
    called: list[Any] = []
    report = audit(cycle, dumps=called.append, loads=json.loads)
    assert report.status == "unsupported"
    assert kinds(report) == [("$[0]", "cycle")]
    assert not called

    failed = roundtrip({"a": object()})
    assert failed.status == "dumps_error"
    assert [(f.kind, f.after_type, f.after) for f in failed.findings] == [
        ("dumps_error", "TypeError", None)
    ]


def test_ac05_keys_length_and_sets() -> None:
    before = {"a": 1, "b": [1, 2], "c": {1, 2}}
    after = {"b": [1], "c": {1, 3}, "d": 0}
    assert kinds(audit(before, **constant(after))) == [
        ("$.a", "missing_key"),
        ("$.b", "length_changed"),
        ("$.c", "value_changed"),
        ("$.d", "added_key"),
    ]


def test_ac06_no_values_and_input_unchanged() -> None:
    secret = "synthetic-secret-value"
    data = {"k": secret, "t": (secret,), "s": {secret}}
    original = copy.deepcopy(data)

    def mutate(value: Any) -> str:
        value["k"] = secret + "-mutated"
        value["s"].add("x")
        return json.dumps(value, default=list)

    report = audit(data, dumps=mutate, loads=json.loads)
    assert report.total_findings
    assert secret not in report.to_json() + repr(report)
    assert data == original

    def fail(_: Any) -> Any:
        raise RuntimeError(secret)

    for kwargs in ({"dumps": fail}, {"loads": fail}):
        assert secret not in roundtrip({"k": secret}, **kwargs).to_json()
    with pytest.raises(LimitExceeded) as error:
        roundtrip([secret, secret], max_nodes=1)
    assert secret not in str(error.value)


def test_ac07_limits_truncation_determinism() -> None:
    with pytest.raises(LimitExceeded, match="max_depth"):
        roundtrip([[[1]]], max_depth=2)
    assert roundtrip([[[1]]], max_depth=3).status == "ok"
    with pytest.raises(LimitExceeded, match="max_nodes"):
        roundtrip([1, 2, 3], max_nodes=3)
    assert roundtrip([1, 2, 3], max_nodes=4).nodes == 4

    data = [(i,) for i in range(5)]
    report = roundtrip(data, max_findings=2)
    assert (len(report.findings), report.total_findings, report.truncated) == (2, 5, True)

    mixed = {"s": {"b", "a", "c"}, frozenset({"x", "y"}): (1,)}
    runs = [audit(mixed, include_values=True, **constant({"s": ["a"]})).to_json() for _ in range(2)]
    assert runs[0] == runs[1]
