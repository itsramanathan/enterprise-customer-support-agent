"""`DeterministicEmbeddingProvider` — the ONE `EmbeddingProvider` adapter
this slice ships (`docs/specs/phase2-contracts.md` §3): sha256-seeded,
dimension-fixed, offline, reproducible. "Good enough to prove
provenance, scoping, and activation — not semantic quality." No model
id anywhere in this module (§3's own rule).

`select_embedding_provider(settings)` is keyed by
`Settings.knowledge_embedding_provider` and is the refusal point for an
unset/unrecognized value — see `api/config.py`'s module docstring for why
the field itself defaults to `"deterministic"` rather than `None`. Wired
into `create_app` the same way `adapters/platform/identity.py`'s
`select_identity_provider` is.
"""
from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass

from enterprise_support_agent.api.config import Settings


class UnknownEmbeddingProviderError(RuntimeError):
    """Raised by `select_embedding_provider` when
    `Settings.knowledge_embedding_provider` is `None` or any value other
    than `"deterministic"` — the only adapter this slice has. Same
    fail-closed discipline as
    `adapters.platform.identity.ProductionIdentityProviderUnavailableError`:
    refusing to start beats silently substituting a provider nobody
    configured."""


@dataclass
class DeterministicEmbeddingProvider:
    """`dimensions` is a plain constructor argument (callers pass
    `Settings.embedding_dimensions`) rather than read from `Settings`
    internally, so this class stays a pure, settings-agnostic
    `EmbeddingProvider` — `select_embedding_provider` below is the one
    place that reads `Settings` to construct it."""

    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        # sha256-seeded: expand the digest with a counter-appended hash
        # (a simple deterministic PRF) until there are enough bytes for
        # `dimensions` signed floats, 4 bytes each.
        needed_bytes = self.dimensions * 4
        digest = b""
        counter = 0
        seed = text.encode("utf-8")
        while len(digest) < needed_bytes:
            digest += hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            counter += 1
        raw = struct.unpack(f">{self.dimensions}i", digest[:needed_bytes])
        # Signed 32-bit ints, centered and scaled to roughly [-1, 1]
        # before normalization — the exact pre-normalization scale
        # doesn't matter, only that it is deterministic and (see below)
        # never produces an all-zero vector.
        values = [v / 2_147_483_648.0 for v in raw]
        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0.0:
            # Astronomically unlikely for a 32-bit-int-derived vector of
            # any real dimension, but guaranteed non-zero BY CONSTRUCTION
            # rather than by luck (advisor note) — nudge one component so
            # normalization is always well-defined.
            values[0] = 1.0
            norm = 1.0
        return [v / norm for v in values]


def select_embedding_provider(settings: Settings) -> DeterministicEmbeddingProvider:
    """Resolves the `EmbeddingProvider` for this process. Raises
    `UnknownEmbeddingProviderError` for `None` or anything other than
    `"deterministic"` — the only value this slice recognizes (§3)."""
    if settings.knowledge_embedding_provider != "deterministic":
        raise UnknownEmbeddingProviderError(
            "Refusing to start: KNOWLEDGE_EMBEDDING_PROVIDER="
            f"{settings.knowledge_embedding_provider!r} is not a recognized adapter. "
            "Only 'deterministic' exists in this slice (phase2-contracts.md §3)."
        )
    return DeterministicEmbeddingProvider(dimensions=settings.embedding_dimensions)
