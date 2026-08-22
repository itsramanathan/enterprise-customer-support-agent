"""2PC: prepare/confirm/validate_side_effect (ADR 0015). Every isSideEffecting
call gates on Governance.evaluate_policy before confirming (ADR 0023 rule 4);
a missing/non-allow decision defaults to deny, never real logic — only a
pass-through check of the canned decision."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import PolicyEvaluationRequest
from enterprise_support_agent.domain.plans import ToolResult
from enterprise_support_agent.ports.governance_guardrail import GovernanceGuardrail
from enterprise_support_agent.trace import emit


class TwoPhaseToolExecutor:
    def __init__(
        self,
        *,
        trace_id: str,
        session_id: str,
        governance: GovernanceGuardrail,
        side_effect_verified: bool = True,
    ) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._governance = governance
        self._side_effect_verified = side_effect_verified

    def prepare(self, tool_name: str, session_id: str) -> str:
        emit(
            "action_tools",
            "prepare",
            "governance",
            f"stub: prepared idempotency key for {tool_name}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return f"idem-{tool_name}"

    def confirm(self, prepared_key: str) -> ToolResult:
        decision = self._governance.evaluate_policy(
            PolicyEvaluationRequest(
                action_name=prepared_key, actor=self._session_id, context={}
            )
        )
        if decision.effect != "allow":
            emit(
                "action_tools",
                "confirm",
                "human_collaboration" if decision.effect == "escalate" else None,
                f"stub: policy effect={decision.effect}, tool call not executed",
                session_id=self._session_id,
                trace_id=self._trace_id,
            )
            return ToolResult(
                tool_name=prepared_key,
                success=False,
                output=decision.effect,
                detail=f"stub: denied by policy effect={decision.effect}",
            )
        emit(
            "action_tools",
            "confirm",
            "agent_runtime",
            "stub: committed prepared call",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return ToolResult(
            tool_name=prepared_key, success=True, output="stub-output", detail="stub: committed"
        )

    def validate_side_effect(self, tool_result: ToolResult) -> bool:
        emit(
            "action_tools",
            "validate_side_effect",
            "agent_runtime",
            f"stub: returned verified={self._side_effect_verified}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return self._side_effect_verified
