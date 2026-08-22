"""Stub TelemetrySink — prints trace events for the audit envelope. No
shipping, no storage."""
from __future__ import annotations

from enterprise_support_agent.trace import emit


class StdoutTelemetrySink:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def record_audit_envelope(self, decision_id: str, effect: str) -> None:
        emit(
            "observability",
            "record_audit_envelope",
            "evaluation",
            f"stub: recorded audit envelope decision_id={decision_id} effect={effect}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
