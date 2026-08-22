"""Deterministic router, depth-capped at 2 (ADR 0028). Stub — canned
delegation task and specialist result; `timed_out` is scenario configuration,
not a computed timeout."""
from __future__ import annotations

from enterprise_support_agent.domain.plans import DelegationTask, SpecialistResult
from enterprise_support_agent.trace import emit


class CapabilityRouter:
    def __init__(
        self, *, trace_id: str, session_id: str, delegation_timed_out: bool = False
    ) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._delegation_timed_out = delegation_timed_out

    def route(self, capability: str, payload: str, parent_plan_id: str) -> DelegationTask:
        emit(
            "agent_coordination",
            "route",
            "agent_coordination",
            f"stub: routed to canned specialist for capability={capability}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return DelegationTask(task_id="task-1", capability=capability, parent_plan_id=parent_plan_id)

    def collect(self, task_id: str) -> SpecialistResult:
        emit(
            "agent_coordination",
            "collect",
            "agent_runtime" if not self._delegation_timed_out else None,
            f"stub: returned timed_out={self._delegation_timed_out}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return SpecialistResult(
            task_id=task_id,
            result_text="" if self._delegation_timed_out else "stub: specialist answer",
            confidence=0.0 if self._delegation_timed_out else 0.88,
            timed_out=self._delegation_timed_out,
        )

    def arbitrate(self, results: list[SpecialistResult]) -> SpecialistResult:
        emit(
            "agent_coordination",
            "arbitrate",
            "agent_runtime",
            "stub: returned first canned result as winner",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return results[0]
