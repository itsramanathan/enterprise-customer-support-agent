"""CoR link 1 (ADR 0021): input rail. Stub — canned pass/fail, no scanning."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import GuardrailCheckResult
from enterprise_support_agent.trace import emit


class InputRail:
    def __init__(self, *, trace_id: str, session_id: str, passed: bool = True) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._passed = passed

    def check(self, raw_text: str) -> GuardrailCheckResult:
        emit(
            "governance",
            "input_rail.check",
            "governance" if self._passed else None,
            f"stub: returned passed={self._passed}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return GuardrailCheckResult(
            passed=self._passed,
            violated_policies=[] if self._passed else ["input_toxicity"],
            sanitized_content=raw_text,
        )
