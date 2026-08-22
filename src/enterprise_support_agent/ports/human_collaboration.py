"""ApprovalQueue, HandoffGateway ports — derived, no TS contract ever existed
for this module (BLUEPRINT.md §5). ADR 0016-0017."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.governance import PolicyDecision


class ApprovalQueue(Protocol):
    def enqueue_escalation(self, decision: PolicyDecision) -> str:
        """Returns the queued ticket id."""
        ...


class HandoffGateway(Protocol):
    def create_handoff(self, session_id: str, ticket_id: str) -> str:
        """Returns the signed handoff envelope id."""
        ...
