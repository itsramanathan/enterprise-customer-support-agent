"""RED-first structural tests for `ports/knowledge_ingestion.py` (ADR 0037,
`docs/specs/phase2-contracts.md` §8): the three Protocols this slice adds
(`KnowledgeIngestion`, `EmbeddingProvider`, `ChunkingStrategy`) exist with
the exact call shapes the contract states, so a group-(c) adapter has a
concrete Protocol to duck-type against.

`ChunkingStrategy.chunk(text, options) -> list[str]` is a DIFFERENT shape
from the existing stub `adapters/knowledge/chunking_fixed_window.py`'s
`chunk(self, text) -> ChunkingOptions` (single positional arg, returns
options rather than consuming them) — the stub is left untouched per this
group's scope fence (group (c) makes it real against the new Protocol).
This test only pins the Protocol's own shape via `inspect.signature`, not
any adapter's conformance to it.
"""
from __future__ import annotations

import inspect
from typing import Protocol, get_type_hints

from enterprise_support_agent.domain.knowledge import ChunkingOptions
from enterprise_support_agent.ports.knowledge_ingestion import (
    ChunkingStrategy,
    EmbeddingProvider,
    KnowledgeIngestion,
)


def test_knowledge_ingestion_is_a_protocol_with_run() -> None:
    assert issubclass(KnowledgeIngestion, Protocol)  # type: ignore[arg-type]
    assert hasattr(KnowledgeIngestion, "run")
    run_params = list(inspect.signature(KnowledgeIngestion.run).parameters)
    assert run_params == ["self", "job_id"]


def test_embedding_provider_is_a_protocol_with_dimensions_and_embed() -> None:
    assert issubclass(EmbeddingProvider, Protocol)  # type: ignore[arg-type]
    embed_params = list(inspect.signature(EmbeddingProvider.embed).parameters)
    assert embed_params == ["self", "texts"]
    hints = get_type_hints(EmbeddingProvider)
    assert hints.get("dimensions") is int


def test_chunking_strategy_is_a_protocol_with_chunk_text_options() -> None:
    """§8: `def chunk(self, text: str, options: ChunkingOptions) -> list[str]`
    — two positional params beyond self, options typed as the existing
    `ChunkingOptions` dataclass (not widened or replaced)."""
    assert issubclass(ChunkingStrategy, Protocol)  # type: ignore[arg-type]
    sig = inspect.signature(ChunkingStrategy.chunk)
    params = list(sig.parameters)
    assert params == ["self", "text", "options"]
    hints = get_type_hints(ChunkingStrategy.chunk)
    assert hints.get("options") is ChunkingOptions
    assert hints.get("text") is str
