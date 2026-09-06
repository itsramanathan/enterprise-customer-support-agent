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

from enterprise_support_agent.adapters.knowledge.embedding_openai_compatible import (
    OpenAiCompatibleEmbeddingProvider,
)
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.ports.knowledge_ingestion import EmbeddingProvider


class UnknownEmbeddingProviderError(RuntimeError):
    """Raised by `select_embedding_provider` when
    `Settings.knowledge_embedding_provider` is `None` or any value outside
    the recognized set (`"deterministic"`, `"openai_compatible"`). Same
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


def select_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Resolves the `EmbeddingProvider` for this process. Raises
    `UnknownEmbeddingProviderError` for `None` or anything outside the
    recognized set — `"deterministic"` (§3) and `"openai_compatible"`
    (TASK-0015, DEC-04, §15.11).

    The return type is the `EmbeddingProvider` Protocol, not a concrete
    class: two adapters now satisfy it, and a caller that reached for a
    deterministic-only attribute would be a bug `mypy src` catches here
    rather than at runtime in production.

    This function is the ONE place that reads `Settings` to build a
    provider — both adapters stay settings-agnostic. The DEC-04
    completeness and environment rules are enforced earlier still, at
    `Settings` construction (`api/config.py`'s
    `_validate_embedding_provider`), so by the time control reaches here
    the base URL / model / key triple is known to be present."""
    provider = settings.knowledge_embedding_provider
    if provider == "deterministic":
        return DeterministicEmbeddingProvider(dimensions=settings.embedding_dimensions)
    if provider == "openai_compatible":
        # `Settings` has already refused this combination if any of the
        # three were unset, so the asserts document that guarantee rather
        # than re-deriving it — and narrow `str | None` to `str` for mypy.
        # Review advisory 3, declined deliberately: NOT narrowed to a
        # plain cast. config.py's `_validate_url_sync_and_embedding_provider`
        # is load-bearing here — if a refactor ever moves or drops that
        # refusal, this assert is what turns "dial an endpoint built from
        # None" into a loud failure at the seam that assumed it.
        base_url = settings.knowledge_embedding_base_url
        model = settings.knowledge_embedding_model
        api_key = settings.knowledge_embedding_api_key
        assert base_url and model and api_key, (
            "Settings._validate_embedding_provider must refuse an incomplete "
            "openai_compatible configuration before this point"
        )
        return OpenAiCompatibleEmbeddingProvider(
            base_url=base_url,
            model=model,
            api_key=api_key,
            dimensions=settings.embedding_dimensions,
            timeout_s=settings.knowledge_embedding_timeout_s,
            batch_size=settings.knowledge_embedding_batch_size,
        )
    raise UnknownEmbeddingProviderError(
        "Refusing to start: KNOWLEDGE_EMBEDDING_PROVIDER="
        f"{provider!r} is not a recognized adapter. Only 'deterministic' "
        "(phase2-contracts.md §3) and 'openai_compatible' (§15.11, DEC-04) exist."
    )
