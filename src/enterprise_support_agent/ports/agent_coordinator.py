"""AgentCoordinator port (was IAgentCoordinator.ts). ADR 0028-0030."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.plans import DelegationTask, SpecialistResult


class AgentCoordinator(Protocol):
    def route(
        self, capability: str, payload: str, parent_plan_id: str
    ) -> DelegationTask: ...

    def collect(self, task_id: str) -> SpecialistResult: ...

    def arbitrate(self, results: list[SpecialistResult]) -> SpecialistResult: ...
