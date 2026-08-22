"""Chains the four rails, fail-closed default (ADR 0021). This is the only
place Chain-of-Responsibility short-circuiting happens; each rail itself
stays a single canned check."""
from __future__ import annotations

from enterprise_support_agent.adapters.governance.rails.dialog_rail import DialogRail
from enterprise_support_agent.adapters.governance.rails.execution_rail import ExecutionRail
from enterprise_support_agent.adapters.governance.rails.input_rail import InputRail
from enterprise_support_agent.adapters.governance.rails.output_rail import OutputRail
from enterprise_support_agent.domain.governance import (
    GuardrailCheckResult,
    PolicyDecision,
    PolicyEvaluationRequest,
)


class GuardrailCascade:
    def __init__(
        self,
        *,
        trace_id: str,
        session_id: str,
        input_passed: bool = True,
        output_passed: bool = True,
        policy_effect: str = "allow",
    ) -> None:
        self._input_rail = InputRail(trace_id=trace_id, session_id=session_id, passed=input_passed)
        self._dialog_rail = DialogRail(trace_id=trace_id, session_id=session_id)
        self._execution_rail = ExecutionRail(
            trace_id=trace_id, session_id=session_id, effect=policy_effect
        )
        self._output_rail = OutputRail(
            trace_id=trace_id, session_id=session_id, passed=output_passed
        )

    def verify_input_message(self, raw_text: str) -> GuardrailCheckResult:
        input_result = self._input_rail.check(raw_text)
        if not input_result.passed:
            return input_result
        return self._dialog_rail.check(input_result.sanitized_content)

    def verify_output_response(self, response_text: str) -> GuardrailCheckResult:
        return self._output_rail.check(response_text)

    def evaluate_policy(self, request: PolicyEvaluationRequest) -> PolicyDecision:
        return self._execution_rail.check(request)
