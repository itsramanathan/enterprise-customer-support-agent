"""RED-first tests for `adapters/knowledge/embedding_deterministic.py`
(`docs/specs/phase2-contracts.md` §3, TASK-0004 c1-3): the ONE embedding
adapter this slice ships — sha256-seeded, dimension-fixed, offline,
reproducible. Also covers `select_embedding_provider`, the
`KNOWLEDGE_EMBEDDING_PROVIDER`-keyed selection function wired into
`create_app` the same way `select_identity_provider` is
(`adapters/platform/identity.py`).
"""
from __future__ import annotations

import math

import pytest

from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
    DeterministicEmbeddingProvider,
    UnknownEmbeddingProviderError,
    select_embedding_provider,
)
from enterprise_support_agent.api.config import Settings


def test_dimensions_attr_matches_constructor_argument() -> None:
    provider = DeterministicEmbeddingProvider(dimensions=32)
    assert provider.dimensions == 32


async def _embed_one(provider: DeterministicEmbeddingProvider, text: str) -> list[float]:
    vectors = await provider.embed([text])
    assert len(vectors) == 1
    return vectors[0]


def test_identical_text_produces_identical_vector() -> None:
    import asyncio

    provider = DeterministicEmbeddingProvider(dimensions=16)
    v1 = asyncio.run(_embed_one(provider, "hello world"))
    v2 = asyncio.run(_embed_one(provider, "hello world"))
    assert v1 == v2


def test_different_text_produces_different_vector() -> None:
    import asyncio

    provider = DeterministicEmbeddingProvider(dimensions=16)
    v1 = asyncio.run(_embed_one(provider, "hello world"))
    v2 = asyncio.run(_embed_one(provider, "goodbye world"))
    assert v1 != v2


def test_vector_has_the_configured_dimensions() -> None:
    import asyncio

    provider = DeterministicEmbeddingProvider(dimensions=48)
    vector = asyncio.run(_embed_one(provider, "some text"))
    assert len(vector) == 48


def test_vector_is_l2_normalized() -> None:
    import asyncio

    provider = DeterministicEmbeddingProvider(dimensions=16)
    vector = asyncio.run(_embed_one(provider, "some text"))
    norm = math.sqrt(sum(x * x for x in vector))
    assert norm == pytest.approx(1.0, rel=1e-6)


def test_embed_handles_multiple_texts_in_order() -> None:
    import asyncio

    async def _run() -> list[list[float]]:
        provider = DeterministicEmbeddingProvider(dimensions=8)
        return await provider.embed(["a", "b", "a"])

    vectors = asyncio.run(_run())
    assert len(vectors) == 3
    assert vectors[0] == vectors[2]
    assert vectors[0] != vectors[1]


def test_select_embedding_provider_returns_deterministic_for_deterministic() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_embedding_provider="deterministic")
    provider = select_embedding_provider(settings)
    assert isinstance(provider, DeterministicEmbeddingProvider)
    assert provider.dimensions == settings.embedding_dimensions


def test_select_embedding_provider_refuses_unknown_value() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_embedding_provider="some-cloud-vendor")
    with pytest.raises(UnknownEmbeddingProviderError):
        select_embedding_provider(settings)


def test_select_embedding_provider_refuses_none() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_embedding_provider=None)
    with pytest.raises(UnknownEmbeddingProviderError):
        select_embedding_provider(settings)
