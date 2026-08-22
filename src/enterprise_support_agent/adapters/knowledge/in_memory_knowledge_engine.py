"""Stub KnowledgeEngine for the walking skeleton. Two canned chunks per
retrieval, no real ranking or ingestion."""
from __future__ import annotations

from enterprise_support_agent.domain.knowledge import (
    ConflictEvent,
    ContextSelectionResult,
    KnowledgeChunk,
)
from enterprise_support_agent.trace import emit


class InMemoryKnowledgeEngine:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def retrieve_candidates(self, query: str) -> list[KnowledgeChunk]:
        emit(
            "knowledge",
            "retrieve_candidates",
            "agent_runtime",
            "stub: returned 2 canned chunks",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return [
            KnowledgeChunk(chunk_id="kb-1", source="faq", text="Reset via settings.", score=0.9),
            KnowledgeChunk(chunk_id="kb-2", source="faq", text="Contact billing for refunds.", score=0.7),
        ]

    def select_context(
        self, query: str, candidate_chunks: list[KnowledgeChunk]
    ) -> ContextSelectionResult:
        emit(
            "knowledge",
            "select_context",
            "agent_runtime",
            "stub: selected top canned chunk",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return ContextSelectionResult(
            selected_chunks=candidate_chunks[:1], rationale="stub: highest canned score"
        )

    def run_nightly_batch_sync(self) -> None:
        emit(
            "knowledge",
            "run_nightly_batch_sync",
            None,
            "stub: ingested 0 documents",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )

    def publish_conflict_event(self, event: ConflictEvent) -> None:
        emit(
            "knowledge",
            "publish_conflict_event",
            "observability",
            f"stub: published conflict for {event.chunk_ids}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
