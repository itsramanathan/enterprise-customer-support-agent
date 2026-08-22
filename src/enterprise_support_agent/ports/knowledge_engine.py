"""KnowledgeEngine port (was IKnowledgeEngine.ts). ADR 0001-0004."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.knowledge import (
    ConflictEvent,
    ContextSelectionResult,
    KnowledgeChunk,
)


class KnowledgeEngine(Protocol):
    def retrieve_candidates(self, query: str) -> list[KnowledgeChunk]: ...

    def select_context(
        self, query: str, candidate_chunks: list[KnowledgeChunk]
    ) -> ContextSelectionResult: ...

    def run_nightly_batch_sync(self) -> None: ...

    def publish_conflict_event(self, event: ConflictEvent) -> None: ...
