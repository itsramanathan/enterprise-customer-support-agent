"""KnowledgeIngestion port and the ADR 0004 strategy ports made concrete
(ADR 0037; `docs/specs/phase2-contracts.md` §8).

`ports/knowledge_engine.py` (`retrieve_candidates`/`select_context`/
`run_nightly_batch_sync`/`publish_conflict_event`) is READ-side and
batch-side only and is not mutated by this module — mixing write-side
lifecycle verbs into it would couple a future `KnowledgeEngine` consumer
(the conversation runtime) to ingestion concerns it must never call (ADR
0037 §2.3).

Slice 1 binds an inline `KnowledgeIngestion` adapter (executes
synchronously inside the request, ADR 0037 §2.4) and a deterministic
`EmbeddingProvider` — neither adapter lives here; this module is the port
layer only. `ChunkingStrategy.chunk(text, options)` is the REAL shape ADR
0004 always intended; the existing stub
(`adapters/knowledge/chunking_fixed_window.py`, `chunk(self, text) ->
ChunkingOptions`) predates this port and is made real against it in a
later group of this task, not here (scope fence).
"""
from __future__ import annotations

from typing import Protocol
from uuid import UUID

from enterprise_support_agent.domain.knowledge import ChunkingOptions, IngestionJob


class KnowledgeIngestion(Protocol):
    """§2: `POST .../train` creates an `IngestionJob` and hands it to this
    port. Slice 1's adapter runs the job's stages synchronously and
    returns the job in its terminal state (`succeeded` or `failed`); a
    later worker-backed adapter changes no contract (the API shape — 202
    + poll — is already asynchronous)."""

    async def run(self, job_id: UUID) -> IngestionJob: ...


class EmbeddingProvider(Protocol):
    """§3: selected by `KNOWLEDGE_EMBEDDING_PROVIDER` (env, via
    `api/config.py`); `dimensions` must equal the column width migration
    0007 declares (`tests/api/test_embedding_dimensions_drift.py`)."""

    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class ChunkingStrategy(Protocol):
    """ADR 0004; §2's pipeline stage `chunk (ChunkingStrategy port, fixed-
    window baseline: KNOWLEDGE_CHUNK_WINDOW_CHARS default 800, overlap
    100)`. Takes the (already-sanitized) content and the options that
    parametrize the strategy, returns the ordered list of chunk texts."""

    def chunk(self, text: str, options: ChunkingOptions) -> list[str]: ...
