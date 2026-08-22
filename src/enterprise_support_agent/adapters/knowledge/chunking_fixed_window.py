"""Strategy: FixedWindowChunkingStrategy (ADR 0004 default). Stub — no
chunking logic, returns the canned window size unchanged."""
from __future__ import annotations

from enterprise_support_agent.domain.knowledge import ChunkingOptions
from enterprise_support_agent.trace import emit


class FixedWindowChunkingStrategy:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def chunk(self, text: str) -> ChunkingOptions:
        emit(
            "knowledge",
            "chunk",
            None,
            "stub: returned ChunkingOptions(fixed_window, 256)",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return ChunkingOptions(strategy_name="fixed_window", window_size=256)
