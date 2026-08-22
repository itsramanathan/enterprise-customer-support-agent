"""CoR link 2 (ADR 0021): dialog rail. Stub — canned pass, no dialog-state
policy evaluation."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import GuardrailCheckResult
from enterprise_support_agent.trace import emit


class DialogRail:
    def __init__(self, *, trace_id: str, session_id: str, passed: bool = True) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._passed = passed

    def check(self, sanitized_content: str) -> GuardrailCheckResult:
        emit(
            "governance",
            "dialog_rail.check",
            "agent_runtime" if self._passed else None,
            f"stub: returned passed={self._passed}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return GuardrailCheckResult(passed=self._passed, sanitized_content=sanitized_content)
