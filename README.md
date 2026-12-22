# serialization-audit

Detect information loss in caller-provided serialization round trips.

`loads(dumps(x))` can silently change types, dictionary keys, numeric precision or time zones.
`serialization-audit` runs your round trip once and reports each loss with its kind and path.

## Install

    pip install serialization-audit

Python 3.11 or newer, no dependencies.

## Quickstart

```python
import json

from serialization_audit import audit, tuple_as_list

data = {"t": (1, 2), 1: "x"}

report = audit(data, dumps=json.dumps, loads=json.loads)
assert report.status == "differences"
assert [(f.path, f.kind) for f in report.findings] == [
    ("$.t", "type_changed"),
    ("$[1]", "key_type_changed"),
]

accepted = audit(data, dumps=json.dumps, loads=json.loads, equivalences=[tuple_as_list])
assert [(f.path, f.kind) for f in accepted.findings] == [("$[1]", "key_type_changed")]
assert accepted.suppressed == 1
```

## How an audit works

1. Arguments are validated (`TypeError` / `ValueError`).
2. The input is traversed (`dict`, `list`, `tuple`, `set`, `frozenset`, dataclass instances).
   A cycle gives status `unsupported` and `dumps` is not called.
3. `dumps` receives a deep copy of the input. If the copy fails, it receives the original.
4. `loads` receives whatever `dumps` returned, and its result is compared with the input.

An `Exception` from `dumps` or `loads` is reported as status `dumps_error` or `loads_error`;
only the exception type name is recorded. `BaseException`s such as `KeyboardInterrupt` propagate.

## API

    audit(data, *, dumps, loads, equivalences=(), include_values=False,
          max_depth=100, max_nodes=100_000, max_findings=100) -> AuditReport

An equivalence is `f(path, before, after) -> bool`. It is called for each node whose value or
type differs; returning exactly `True` suppresses that node's findings (its children are still
compared) and adds one to `suppressed`. It is not asked about `missing_key`, `added_key` or
`key_type_changed`, which concern keys rather than values. Exceptions it raises propagate, and it
receives your original objects, so it must not modify them.

`tuple_as_list` accepts a plain `tuple` that came back as a plain `list` of the same length.

## Report fields

`AuditReport` is a frozen dataclass with `to_dict()` and `to_json()`. The dictionary starts with
`schema_version: 1` and `tool: "serialization-audit"`. The report contains counts only, no ratios,
so there are no metric denominators.

| field | meaning |
| --- | --- |
| `status` | `ok`, `differences`, `unsupported`, `dumps_error` or `loads_error` |
| `findings` | at most `max_findings` entries, in traversal order |
| `total_findings` | all findings, including those not listed |
| `truncated` | `True` if `total_findings` exceeds the number listed |
| `suppressed` | number of nodes accepted by an equivalence |
| `nodes` | values visited in the input, containers and leaves (dictionary keys not counted) |

Each `Finding` has `path`, `kind`, `before_type`, `after_type`, `before` and `after`.
`before` / `after` are `None` unless `include_values=True`, and then hold a `repr` cut to 80
characters (set members sorted; `<TypeName>` if `repr` fails, is not valid Unicode or shows a
memory address). For `dumps_error` and `loads_error`, `after_type` is the exception type name.

Paths: `$`, `$.name` for identifier keys, `$['a b']` for other string keys, `$[0]` for positions,
and `$[<repr of key>]` for non-string keys. Keys are part of paths **even when
`include_values=False`**, so do not treat a report as free of data if your keys are sensitive.

### Finding kinds

| kind | meaning |
| --- | --- |
| `type_changed` | different type; numbers of different types that are exactly equal |
| `value_changed` | different value of the same type, different set members, or another `default_factory` |
| `precision_lost` | numbers of different types that are not exactly equal, or unequal floats |
| `key_type_changed` | a key came back as another type with the same `str()` |
| `missing_key` / `added_key` | a key or dataclass field disappeared / appeared |
| `length_changed` | a list or tuple changed length (the common prefix is still compared) |
| `timezone_lost` | aware `datetime` / `time` came back naive, or `tzinfo` was dropped |
| `timezone_changed` | same instant with another UTC offset, or naive came back aware |
| `cycle` | the input contains a reference cycle |
| `dumps_error` / `loads_error` | your function raised |

Comparison rules:

- `True`, `1` and `1.0` are three different values. `NaN` equals `NaN`; `-0.0` differs from `0.0`.
- A container that changes type within its family (`tuple` or namedtuple to `list`, dataclass to
  `dict`, `set` to `list`) is still compared inside. Across families (for example namedtuple to
  `dict`, or `list` to `dict`) only `type_changed` is reported and the contents are not compared,
  so an equivalence that accepts such a change also accepts whatever happened to the contents.
- A `time` whose `tzinfo` has no fixed offset (such as `ZoneInfo`) still counts as having a time
  zone: dropping it is `timezone_lost`.
- A `defaultdict` that keeps its type must keep its `default_factory` when the old or new one is
  `None` or a class (`list`, `int`, ...); other factories are not compared.
- Sets (also against a list or tuple) are compared as type-tagged multisets; any difference is one
  `value_changed` at the set. Equivalences are not applied to individual members, so for example
  `tuple_as_list` does not accept tuples that are set members.

## Limitations

- The library never deserializes anything itself; you own the safety of your serializer.
- No fuzzing: only the data you pass is checked.
- No arbitrary object graph comparison beyond the types above. Other objects are compared with
  `==`, so a class without value equality is reported as `value_changed` after any round trip, as
  is an object whose comparison raises or is ambiguous.
- A time zone that keeps the same offset but loses its identity (for example `ZoneInfo` to a fixed
  offset) is not reported.
- `Decimal("1.0")` and `Decimal("1.00")` are considered equal.
- Order of dictionary keys and set members is not compared.
- State that `==` or the container contents do not cover is not compared: attributes added to
  subclasses of built-in types, `deque.maxlen`, or `fold` on a naive `datetime` / `time`.
- If the input cannot be deep-copied, a `dumps` that mutates its argument mutates your input.
- Reports are deterministic if `dumps` and `loads` are. With `include_values=True`, a custom
  `repr` that itself depends on set iteration order is not normalized.

## Alternatives

- `==` assertions in tests.
- DeepDiff, a general-purpose diff.
- Hypothesis, with round-trip properties.

This package focuses on classifying what a round trip lost, with paths.

## Complexity and limits

One `dumps` and one `loads` call. Traversal and comparison are linear in the number of nodes for
typical data; set members are rendered to order them, which costs more for large nested members.
Memory use includes a deep copy of the input.

| limit | default | when exceeded |
| --- | --- | --- |
| `max_depth` (root is depth 0) | 100 | `LimitExceeded` |
| `max_nodes` | 100,000 | `LimitExceeded` |
| `max_findings` | 100 | list is cut, `truncated` is `True` |

`max_depth` and `max_nodes` bound the input, and also the values that have to be hashed to compare
sets and keys. `LimitExceeded` is a `ValueError`. With a very large `max_depth`, deeply nested set
members can still hit the interpreter's recursion limit, which also raises `LimitExceeded`.
