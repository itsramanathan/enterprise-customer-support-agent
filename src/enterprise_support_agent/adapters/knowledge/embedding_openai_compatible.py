"""`OpenAiCompatibleEmbeddingProvider` — the `EmbeddingProvider` that
resolves DEC-04 (`docs/specs/phase2-contracts.md` §15.11): a real
embedding backend behind an OpenAI-compatible `/v1/embeddings` endpoint,
selected by `KNOWLEDGE_EMBEDDING_PROVIDER=openai_compatible`.

The provider name is deliberately capability-shaped rather than
vendor-shaped: it covers a hosted OpenAI-compatible API *and* a local
model server on the same network, which is the point of the name. There
is **no model identifier, base URL or key anywhere in this module** —
not as a default argument, not in this docstring, not as an "example" a
reader could copy into production. All three arrive as constructor
arguments that `select_embedding_provider` reads off `Settings`, i.e.
off the environment (home CLAUDE.md's "no hardcoded model IDs" rule;
`tests/api/test_embedding_provider_selection.py` proves it mechanically
by scanning this file's own string constants).

**Egress.** This module makes a direct `httpx` call rather than routing
through `adapters/knowledge/safe_http_fetcher.py`. That is a narrowly
pinned exemption to TASK-0014's single-egress guarantee, written into
contracts §14.12, and it holds only because of what this module is:

  * one module, one destination, and that destination comes from env
    alone — no tenant, crawled page, `crawl_config`, uploaded file or
    request body can influence it;
  * `follow_redirects=False`, so an endpoint that 302s to
    `169.254.169.254` gets no second request. Redirects are precisely
    how an env-configured destination becomes an attacker-chosen one,
    and httpx follows them the moment you ask it to;
  * `trust_env=False`, so an ambient proxy variable cannot silently
    reroute the call;
  * an explicit connect/read timeout, never an unbounded wait.

Removing any one of those four turns the exemption into a hole. They are
asserted in `tests/api/test_embedding_openai_compatible.py`, not left to
review.

**Ordering is a correctness property.** Batches are issued sequentially
and the results concatenated in batch order; within a batch, items are
placed by the response's own `index` field. A reordered batch attaches
the wrong vector to every chunk, and nothing downstream would ever
notice.

**Width is validated here, not at the database.** `dimensions` is pinned
to migration 0007's `vector(64)` by
`tests/api/test_embedding_dimensions_drift.py`. A provider whose model
returns a different width (1536 is a common default) is refused loudly
here rather than producing an asyncpg cast error three layers down.

**The key is never surfaced.** It lives in a private attribute, `__repr__`
redacts it, and no code path here puts a response body or a request
header into a log line or an exception message.
"""
from __future__ import annotations

from typing import Any

import httpx

_EMBEDDINGS_PATH_SEGMENT = "embeddings"


class EmbeddingResponseError(RuntimeError):
    """Raised when the configured endpoint does not answer with exactly
    the vectors that were asked for: a non-2xx status, an unparseable
    body, a `data` array whose length differs from the batch, a missing
    `embedding` key, or a vector whose width is not `dimensions`.

    Deliberately carries no response body and no request header — see
    this module's docstring on why the API key must not reach an
    exception message. A short vector raises rather than being padded:
    padding would write a silently wrong embedding that reads as
    plausible for the rest of its life."""


class OpenAiCompatibleEmbeddingProvider:
    """Satisfies `ports/knowledge_ingestion.py`'s `EmbeddingProvider`
    Protocol (`dimensions: int`, `async def embed(texts) -> list[list[float]]`).

    `dimensions` is public because the Protocol declares it so; `api_key`
    is private because nothing outside this object has any business
    reading it.

    `dimensions` is annotated at class level, not only assigned in
    `__init__`: `tests/invariants/test_provider_adapters_reachable_conform.py`
    reads the Protocol's `dimensions: int` as an `ast.AnnAssign` and looks
    for the same shape on every reachable adapter, so an instance-only
    assignment would be invisible to the conformance check even though it
    typechecks."""

    dimensions: int

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        dimensions: int,
        timeout_s: float,
        batch_size: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.dimensions = dimensions
        self._model = model
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._batch_size = batch_size
        self._transport = transport
        self._url = self._resolve_url(base_url)

    @staticmethod
    def _resolve_url(base_url: str) -> str:
        """The URL rule, stated once so it can be tested once
        (`test_a_base_url_that_already_ends_in_embeddings_is_not_doubled`):
        the request goes to `{base_url}/embeddings`, unless `base_url`
        already ends in that segment, in which case it is used as-is.
        Trailing slashes are normalised away first so the two forms of
        the same endpoint cannot produce two different URLs."""
        trimmed = base_url.strip().rstrip("/")
        if trimmed.rsplit("/", 1)[-1] == _EMBEDDINGS_PATH_SEGMENT:
            return trimmed
        return f"{trimmed}/{_EMBEDDINGS_PATH_SEGMENT}"

    def __repr__(self) -> str:
        # No key, and no base URL host either — a repr that lands in a
        # log should not become the place the deployment's embedding
        # endpoint is first written down.
        return f"{type(self).__name__}(dimensions={self.dimensions}, batch_size={self._batch_size}, api_key=<redacted>)"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        # Sequential, NOT asyncio.gather: the concatenation order is the
        # only thing keeping each vector attached to its own chunk.
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout_s,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            for start in range(0, len(texts), self._batch_size):
                batch = texts[start : start + self._batch_size]
                vectors.extend(await self._embed_batch(client, batch))
        return vectors

    async def _embed_batch(self, client: httpx.AsyncClient, batch: list[str]) -> list[list[float]]:
        try:
            response = await client.post(
                self._url,
                json={"model": self._model, "input": batch},
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except httpx.HTTPError as exc:
            # `exc` is re-raised only as its type name: an httpx error's
            # own message can include the request URL, and `from exc`
            # would print the original in a traceback anyway — so the
            # chain is deliberately broken with `from None`.
            raise EmbeddingResponseError(
                f"embedding request failed at the transport layer ({type(exc).__name__})"
            ) from None
        if response.status_code != httpx.codes.OK:
            # Status only. The body is not quoted: a real endpoint has
            # been observed echoing the Authorization header back in its
            # 401 message.
            raise EmbeddingResponseError(
                f"embedding endpoint returned HTTP {response.status_code} (response body not quoted: "
                "it may echo the Authorization header)"
            )
        try:
            payload = response.json()
        except ValueError:
            raise EmbeddingResponseError("embedding endpoint returned a body that is not JSON") from None
        return self._vectors_from(payload, expected=len(batch))

    def _vectors_from(self, payload: Any, *, expected: int) -> list[list[float]]:
        if not isinstance(payload, dict):
            raise EmbeddingResponseError("embedding response was not a JSON object")
        data = payload.get("data")
        if not isinstance(data, list):
            raise EmbeddingResponseError("embedding response has no 'data' array")
        if len(data) != expected:
            raise EmbeddingResponseError(
                f"embedding response returned {len(data)} vectors for {expected} inputs — refusing "
                "rather than guessing which input each belongs to"
            )
        ordered = self._in_request_order(data, expected=expected)
        return [self._vector_from(item) for item in ordered]

    @staticmethod
    def _in_request_order(data: list[Any], *, expected: int) -> list[Any]:
        """The OpenAI-compatible contract gives each item an `index`
        naming the input it belongs to. Honour it when every item carries
        a valid one; fall back to positional order otherwise (a local
        model server may omit the field). Anything in between — indices
        present but not a permutation of `range(expected)` — is refused
        rather than silently re-sorted."""
        indices: list[int | None] = [
            index if isinstance(index := (item.get("index") if isinstance(item, dict) else None), int) else None
            for item in data
        ]
        if all(index is None for index in indices):
            return data
        if sorted(index for index in indices if index is not None) != list(range(expected)):
            raise EmbeddingResponseError(
                "embedding response's 'index' fields are not a permutation of the batch's inputs"
            )
        # Every index is a non-None int here: the permutation check above
        # would have raised otherwise (a None would shorten the sorted
        # list below `expected`). Narrowed explicitly rather than with a
        # `# type: ignore`, so a future edit that weakens the check fails
        # here instead of silently mis-sorting.
        placed: list[tuple[int, Any]] = [
            (index, item) for index, item in zip(indices, data) if index is not None
        ]
        return [item for _, item in sorted(placed, key=lambda pair: pair[0])]

    def _vector_from(self, item: Any) -> list[float]:
        if not isinstance(item, dict):
            raise EmbeddingResponseError("embedding response item was not a JSON object")
        embedding = item.get("embedding")
        if not isinstance(embedding, list):
            raise EmbeddingResponseError("embedding response item has no 'embedding' array")
        if len(embedding) != self.dimensions:
            raise EmbeddingResponseError(
                f"embedding endpoint returned a {len(embedding)}-wide vector, but this deployment's "
                f"knowledge_chunks.embedding column is {self.dimensions}-wide "
                "(EMBEDDING_DIMENSIONS, pinned to migration 0007) — refusing rather than padding or "
                "truncating; configure a model whose output width matches"
            )
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in embedding):
            raise EmbeddingResponseError("embedding response contained a non-numeric component")
        return [float(value) for value in embedding]
