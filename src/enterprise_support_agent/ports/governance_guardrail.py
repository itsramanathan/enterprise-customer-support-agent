"""GovernanceGuardrail port (was IGovernanceGuardrail.ts). ADR 0021-0024."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.governance import (
    GuardrailCheckResult,
    PolicyDecision,
    PolicyEvaluationRequest,
)


class GovernanceGuardrail(Protocol):
    def verify_input_message(self, raw_text: str) -> GuardrailCheckResult: ...

    def verify_output_response(self, response_text: str) -> GuardrailCheckResult: ...

    def evaluate_policy(
        self, request: PolicyEvaluationRequest
    ) -> PolicyDecision: ...
