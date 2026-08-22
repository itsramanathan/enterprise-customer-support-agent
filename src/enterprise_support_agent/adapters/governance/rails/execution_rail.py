"""CoR link 3 (ADR 0021): execution rail — backs evaluate_policy (ADR 0023
rule 4). Stub — canned effect, no OPA/Cedar policy evaluation."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import (
    PolicyDecision,
    PolicyEvaluationRequest,
)
from enterprise_support_agent.trace import emit


class ExecutionRail:
    def __init__(self, *, trace_id: str, session_id: str, effect: str = "allow") -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._effect = effect

    def check(self, request: PolicyEvaluationRequest) -> PolicyDecision:
        handoff = "human_collaboration" if self._effect == "escalate" else "action_tools"
        emit(
            "governance",
            "execution_rail.evaluate_policy",
            handoff,
            f"stub: returned effect={self._effect}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return PolicyDecision(effect=self._effect, reason=f"stub: canned {self._effect}")
