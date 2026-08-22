"""Stub Planner. Returns one canned plan shaped by the intent's low-confidence
flag, which is scenario configuration carried on the intent, not computed."""
from __future__ import annotations

from enterprise_support_agent.domain.knowledge import KnowledgeChunk
from enterprise_support_agent.domain.messages import AgentIntent
from enterprise_support_agent.domain.plans import AgentPlan
from enterprise_support_agent.trace import emit


class StubPlanner:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def generate_plan(
        self, intent: AgentIntent, selected_chunks: list[KnowledgeChunk]
    ) -> AgentPlan:
        steps = ["fallback_clarify"] if intent.is_low_confidence else ["respond_from_context"]
        emit(
            "agent_runtime",
            "generate_plan",
            "agent_runtime",
            f"stub: returned plan steps={steps}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return AgentPlan(plan_id="plan-1", intent=intent, steps=steps)
