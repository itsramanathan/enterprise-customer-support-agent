"""IntentClassifier, Planner, AgentHarness ports (was IAgentRuntime.ts).
ADR 0010-0013."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.knowledge import KnowledgeChunk
from enterprise_support_agent.domain.messages import AgentIntent, UserMessage
from enterprise_support_agent.domain.plans import AgentPlan, ExecutionResult


class IntentClassifier(Protocol):
    def classify_intent(self, message: UserMessage) -> AgentIntent: ...


class Planner(Protocol):
    def generate_plan(
        self, intent: AgentIntent, selected_chunks: list[KnowledgeChunk]
    ) -> AgentPlan: ...


class AgentHarness(Protocol):
    def execute_plan(self, session_id: str, plan: AgentPlan) -> ExecutionResult: ...
