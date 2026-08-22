"""Strategy: ManagedPlatformEmbeddingProvider (ADR 0004 default). Stub — no
embedding logic, returns a canned fixed-length vector."""
from __future__ import annotations

from enterprise_support_agent.trace import emit


class ManagedPlatformEmbeddingProvider:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def embed(self, text: str) -> list[float]:
        emit(
            "knowledge",
            "embed",
            None,
            "stub: returned canned 4-dim vector",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return [0.1, 0.2, 0.3, 0.4]
