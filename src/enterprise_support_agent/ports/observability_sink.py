"""TelemetrySink port — derived, no TS contract ever existed for this module
(BLUEPRINT.md §5). ADR 0018, ADR 0024."""
from __future__ import annotations

from typing import Protocol


class TelemetrySink(Protocol):
    def record_audit_envelope(self, decision_id: str, effect: str) -> None: ...
