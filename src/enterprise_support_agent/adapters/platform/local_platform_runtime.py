"""Stub health/snapshot facade (ADR 0034-0036). Canned health string and
snapshot id, no Kubernetes/Redis/GitOps calls."""
from __future__ import annotations

from enterprise_support_agent.trace import emit


class LocalPlatformRuntime:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def get_health(self) -> str:
        emit(
            "platform",
            "get_health",
            None,
            "stub: returned healthy",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return "healthy"

    def snapshot(self) -> str:
        emit(
            "platform",
            "snapshot",
            None,
            "stub: returned snapshot id",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return "snapshot-1"

    def restore(self, snapshot_id: str) -> None:
        emit(
            "platform",
            "restore",
            None,
            f"stub: restored from {snapshot_id}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
