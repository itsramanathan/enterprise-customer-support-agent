"""CoR link 4 (ADR 0021): output rail. Stub — canned pass/fail, no PII
re-detection before the response reaches Interaction Gateway."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import GuardrailCheckResult
from enterprise_support_agent.trace import emit


class OutputRail:
    def __init__(self, *, trace_id: str, session_id: str, passed: bool = True) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._passed = passed

    def check(self, response_text: str) -> GuardrailCheckResult:
        emit(
            "governance",
            "output_rail.check",
            "interaction" if self._passed else None,
            f"stub: returned passed={self._passed}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return GuardrailCheckResult(
            passed=self._passed,
            violated_policies=[] if self._passed else ["output_pii_leak"],
            sanitized_content=response_text if self._passed else "",
        )
