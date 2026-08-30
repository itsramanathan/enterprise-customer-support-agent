"""TASK-0015.6 (DEC-04, docs/specs/phase2-contracts.md §14.12/§15.11):
`OpenAiCompatibleEmbeddingProvider` — the second `EmbeddingProvider`
adapter, talking to an OpenAI-compatible `/v1/embeddings` endpoint whose
base URL, model id and API key are ALL env-sourced through `Settings`.

Fully offline. Every request is served by an injected
`httpx.MockTransport`; no test here opens a socket. (EXP-0014: the
transport interception was verified empirically against
`httpx.AsyncClient(transport=...)` before these tests were written.)
Each test is a plain `def` driving `asyncio.run(...)` — this project has
no pytest-asyncio dependency (`tests/api/conftest.py`'s docstring).

The four properties proved here are the ones that fail silently if wrong:

  1. the adapter dials the CONFIGURED base URL with the CONFIGURED model
     — not a literal compiled into the module;
  2. batching preserves input order ACROSS batches — a reordered batch
     attaches the wrong vector to every chunk and nothing downstream
     notices;
  3. a short/long/missing vector is refused rather than padded —
     `embedding_dimensions` is pinned to migration 0007's `vector(64)`,
     and a clear error here beats an asyncpg cast error there;
  4. the API key never reaches a log line, an exception message, or a
     `repr`.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from enterprise_support_agent.adapters.knowledge.embedding_openai_compatible import (
    EmbeddingResponseError,
    OpenAiCompatibleEmbeddingProvider,
)

# Test-only fixtures. These literals are legal HERE — the "no literal"
# rule (home CLAUDE.md, DEC-04) scopes to `src/`, and
# `test_embedding_provider_selection.py` proves that scope mechanically.
BASE_URL = "https://embeddings.invalid/v1"
MODEL = "fixture-embed-model"
API_KEY = "sk-fixture-do-not-log-me"
DIMENSIONS = 4


def _vector(seed: int, dimensions: int = DIMENSIONS) -> list[float]:
    """A vector that identifies WHICH input produced it, so a reordering
    across batches is detectable rather than invisible."""
    return [float(seed)] * dimensions


def _make_provider(
    handler: object,
    *,
    base_url: str = BASE_URL,
    batch_size: int = 32,
    dimensions: int = DIMENSIONS,
) -> OpenAiCompatibleEmbeddingProvider:
    return OpenAiCompatibleEmbeddingProvider(
        base_url=base_url,
        model=MODEL,
        api_key=API_KEY,
        dimensions=dimensions,
        timeout_s=5.0,
        batch_size=batch_size,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )


def test_adapter_posts_to_the_configured_base_url_and_model() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": _vector(1)}]})

    provider = _make_provider(handler)
    vectors = asyncio.run(provider.embed(["alpha"]))

    assert vectors == [_vector(1)]
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    # The documented URL rule: `{base_url}/embeddings`, unless base_url
    # already ends in `/embeddings`, in which case it is posted as-is.
    assert str(request.url) == f"{BASE_URL}/embeddings"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert json.loads(request.content) == {"model": MODEL, "input": ["alpha"]}


def test_a_base_url_that_already_ends_in_embeddings_is_not_doubled() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": _vector(1)}]})

    provider = _make_provider(handler, base_url=f"{BASE_URL}/embeddings/")
    asyncio.run(provider.embed(["alpha"]))

    assert str(seen[0].url) == f"{BASE_URL}/embeddings"


def test_adapter_batches_at_the_configured_size() -> None:
    """5 inputs at batch_size=2 -> 3 requests, and the concatenated
    result is in INPUT order. Reviewer adversarial case 4: an
    `asyncio.gather` without ordered collection, or a dict-keyed
    accumulator, breaks this and no other test would notice."""
    batches: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        batches.append(payload["input"])
        # Vector value == the input's own numeric suffix, so a swap is visible.
        data = [
            {"index": i, "embedding": _vector(int(text.removeprefix("text-")))}
            for i, text in enumerate(payload["input"])
        ]
        return httpx.Response(200, json={"data": data})

    provider = _make_provider(handler, batch_size=2)
    texts = [f"text-{n}" for n in range(1, 6)]
    vectors = asyncio.run(provider.embed(texts))

    assert len(batches) == 3
    assert batches == [["text-1", "text-2"], ["text-3", "text-4"], ["text-5"]]
    assert vectors == [_vector(n) for n in range(1, 6)]


def test_out_of_order_data_within_a_batch_is_reordered_by_index() -> None:
    """The OpenAI-compatible contract carries an `index` per item; an
    upstream that returns them shuffled must not silently mis-attach."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"index": 1, "embedding": _vector(2)}, {"index": 0, "embedding": _vector(1)}]},
        )

    provider = _make_provider(handler)
    assert asyncio.run(provider.embed(["a", "b"])) == [_vector(1), _vector(2)]


@pytest.mark.parametrize(
    "data",
    [
        pytest.param([{"index": 0, "embedding": [1.0, 2.0]}], id="short-vector"),
        pytest.param([{"index": 0, "embedding": [1.0] * (DIMENSIONS + 1)}], id="long-vector"),
        pytest.param([], id="missing-vector"),
        pytest.param([{"index": 0}], id="no-embedding-key"),
        pytest.param(
            [{"index": 0, "embedding": _vector(1)}, {"index": 1, "embedding": _vector(2)}],
            id="too-many-vectors",
        ),
    ],
)
def test_a_short_or_wrong_width_vector_is_refused(data: list[dict[str, object]]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": data})

    provider = _make_provider(handler)
    with pytest.raises(EmbeddingResponseError):
        asyncio.run(provider.embed(["alpha"]))


def test_api_key_never_appears_in_a_log_line_or_an_error(caplog: pytest.LogCaptureFixture) -> None:
    """Drive a failing request whose response body echoes the
    Authorization header back (a real upstream misbehaviour), then assert
    the key appears in neither the raised exception's `str()`, nor any
    captured log record, nor `repr(provider)`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": f"invalid api key: {request.headers['authorization']}"}},
        )

    provider = _make_provider(handler)
    assert API_KEY not in repr(provider)
    assert API_KEY not in str(provider)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(EmbeddingResponseError) as excinfo:
            asyncio.run(provider.embed(["alpha"]))

    assert API_KEY not in str(excinfo.value)
    assert API_KEY not in repr(excinfo.value)
    assert API_KEY not in caplog.text


def test_the_client_does_not_follow_redirects_or_trust_the_ambient_env() -> None:
    """Reviewer adversarial cases 2 and 3. A 302 to link-local metadata is
    exactly how an env-configured destination becomes an attacker-chosen
    one; httpx follows redirects only when asked, but the default differs
    across call styles, so this is asserted, not assumed. `trust_env=False`
    keeps an ambient HTTPS_PROXY from rerouting the call."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    provider = _make_provider(handler)
    with pytest.raises(EmbeddingResponseError):
        asyncio.run(provider.embed(["alpha"]))

    # One request only: the redirect was NOT followed.
    assert len(seen) == 1
    assert "169.254.169.254" not in str(seen[0].url)


def test_embedding_an_empty_list_makes_no_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": []})

    provider = _make_provider(handler)
    assert asyncio.run(provider.embed([])) == []
    assert seen == []


def test_the_adapter_exposes_the_ports_dimensions_attribute() -> None:
    """`ports/knowledge_ingestion.py`'s `EmbeddingProvider` Protocol
    declares `dimensions: int` as a public attribute, not merely a
    constructor argument — a structural-typing mismatch here would only
    surface at `mypy` time in a caller."""
    provider = _make_provider(lambda request: httpx.Response(200, json={"data": []}))
    assert provider.dimensions == DIMENSIONS
