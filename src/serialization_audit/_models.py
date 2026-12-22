"""Report data model."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

Status = Literal["ok", "differences", "unsupported", "dumps_error", "loads_error"]
Kind = Literal[
    "type_changed",
    "value_changed",
    "precision_lost",
    "key_type_changed",
    "missing_key",
    "added_key",
    "length_changed",
    "timezone_lost",
    "timezone_changed",
    "cycle",
    "dumps_error",
    "loads_error",
]


class LimitExceeded(ValueError):
    """A documented limit was exceeded; no report is produced."""


@dataclass(frozen=True)
class Finding:
    """One difference (or the reason no comparison was possible) at ``path``."""

    path: str
    kind: Kind
    before_type: str | None
    after_type: str | None
    before: str | None = None
    after: str | None = None


@dataclass(frozen=True)
class AuditReport:
    """Result of :func:`serialization_audit.audit`."""

    status: Status
    findings: tuple[Finding, ...]
    total_findings: int
    truncated: bool
    suppressed: int
    nodes: int

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation of the report."""
        return {
            "schema_version": 1,
            "tool": "serialization-audit",
            "status": self.status,
            "findings": [asdict(finding) for finding in self.findings],
            "total_findings": self.total_findings,
            "truncated": self.truncated,
            "suppressed": self.suppressed,
            "nodes": self.nodes,
        }

    def to_json(self) -> str:
        """Return the report as deterministic JSON text."""
        return json.dumps(
            self.to_dict(), sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False
        )
