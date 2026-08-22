"""Stub budget/reservation check and semantic cache (ADR 0019-0020). Canned
availability/hit flags, no accounting or namespacing."""
from __future__ import annotations

from enterprise_support_agent.trace import emit


class InMemoryBudgetGate:
    def __init__(self, *, trace_id: str, session_id: str, budget_available: bool = True) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._budget_available = budget_available

    def reserve(self, tenant_id: str, estimated_tokens: int) -> bool:
        emit(
            "economics",
            "reserve",
            "agent_runtime" if self._budget_available else "human_collaboration",
            f"stub: returned available={self._budget_available}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return self._budget_available


class InMemorySemanticCache:
    def __init__(self, *, trace_id: str, session_id: str, cache_hit: bool = False) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._cache_hit = cache_hit

    def get(self, cache_key: str) -> str | None:
        emit(
            "economics",
            "cache.get",
            "agent_runtime" if self._cache_hit else None,
            f"stub: returned hit={self._cache_hit}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return "stub: cached response" if self._cache_hit else None

    def put(self, cache_key: str, value: str) -> None:
        emit(
            "economics",
            "cache.put",
            None,
            "stub: stored value under canned key",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
