"""Stub queue, derived port (ADR 0016-0017). Canned ticket id and handoff id,
no SLA/lease mechanics."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import PolicyDecision
from enterprise_support_agent.trace import emit


class InMemoryApprovalQueue:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def enqueue_escalation(self, decision: PolicyDecision) -> str:
        emit(
            "human_collaboration",
            "enqueue_escalation",
            None,
            f"stub: queued ticket for effect={decision.effect}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return "ticket-1"

    def create_handoff(self, session_id: str, ticket_id: str) -> str:
        emit(
            "human_collaboration",
            "create_handoff",
            "agent_runtime",
            f"stub: created handoff for {ticket_id}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return "handoff-1"
