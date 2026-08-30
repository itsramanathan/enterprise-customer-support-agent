"""TASK-0015.5 (§15.5): retrieval-preview page provenance serialization.

`.2` already delivers the join, the active-snapshot membership test and
`RetrievedChunkRow`'s three provenance fields (`page_canonical_url`,
`page_version_id`, `page_fetched_at`) — see `api/repository.py`'s
`RetrievedChunkRow` and `FakeKnowledgeRepository.retrieve`. This module
only pins the route's serialization of those fields: a URL chunk carries
a `page` object, a non-URL chunk carries no `page` key at all (absence,
never null — §15.5), and a page version outside the active snapshot never
reaches the response (`.2`'s membership guarantee, proven from this API
surface per the brief's adversarial case 5).

Chunk-with-provenance setup reaches into `FakeKnowledgeRepository`'s
private `_chunks`/`_sources` state the same way
`test_knowledge_upload_download.py` and `test_knowledge_rescan.py` already
do (`repo._blobs`, `repo._sources`) — the fake's public surface
(`stage_chunks`) does not accept a `page_version_id`, only
`copy_chunks_by_reference` (the resync path) produces one, so a from-
scratch first-crawl chunk is seeded directly here, exactly as `.3`'s
worker will eventually produce one.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
    DeterministicEmbeddingProvider,
)
from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository, _Chunk

SETTINGS = Settings(session_secret="a" * 32)
_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)
_FETCHED_AT = datetime(2026, 8, 30, 4, 0, 0, tzinfo=timezone.utc)
_OLDER_FETCHED_AT = datetime(2026, 8, 1, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")

DEMO_AGENT = AgentRow(id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft", created_at=_NOW, updated_at=_NOW)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"

_EMBEDDER = DeterministicEmbeddingProvider(dimensions=SETTINGS.embedding_dimensions)


def _embed(text: str) -> list[float]:
    return asyncio.run(_EMBEDDER.embed([text]))[0]


def _memberships() -> list[MembershipRow]:
    return [MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor")]


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT], memberships=_memberships())
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _editor(app: FastAPI) -> TestClient:
    return _client_for(app, EDITOR_USER_ID)


def _create_and_train(client: TestClient, *, content: str = "base placeholder content", title: str = "Doc") -> str:
    created = client.post(f"{_BASE}/sources", json={"source_type": "text", "title": title, "content": content})
    assert created.status_code == 201, created.text
    source = created.json()["source"]
    trained = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert trained.status_code == 202, trained.text
    assert trained.json()["job"]["status"] == "succeeded"
    return source["id"]


def _seed_page_chunk(
    repo: FakeKnowledgeRepository,
    *,
    source_id: uuid.UUID,
    source_version_id: uuid.UUID,
    canonical_url: str,
    text: str,
    fetched_at: datetime,
    is_member: bool,
    ordinal: int = 50,
):
    """Seeds one page + page version + (optionally) snapshot membership +
    a chunk referencing that page version, mirroring what a real crawl
    (`.3`) would have produced — `.2`'s public repository methods build
    everything except the chunk-to-page link, which only
    `copy_chunks_by_reference` produces today (a resync path, not a
    from-scratch first crawl)."""
    page = asyncio.run(
        repo.upsert_page(WORKSPACE_ID, AGENT_ID, source_id, canonical_url=canonical_url, now=fetched_at)
    )
    page_version = asyncio.run(
        repo.insert_page_version(
            page.id, fetched_at=fetched_at, http_status=200, content_sha256="deadbeef", content=text, byte_size=len(text)
        )
    )
    if is_member:
        asyncio.run(repo.add_snapshot_member(source_version_id, page_version.id, ordinal=ordinal))
    repo._chunks.append(
        _Chunk(
            id=uuid.uuid4(),
            source_id=source_id,
            source_version_id=source_version_id,
            ordinal=ordinal,
            text=text,
            embedding=_embed(text),
            page_version_id=page_version.id,
        )
    )
    return page, page_version


def test_url_chunk_carries_page_provenance() -> None:
    app, repo = _app_and_repo()
    editor = _editor(app)
    source_id = uuid.UUID(_create_and_train(editor, title="Pricing Docs"))
    active_version_id = repo._sources[source_id].active_version_id
    assert active_version_id is not None

    chunk_text = "our enterprise pricing starts at $999 per month"
    _page, page_version = _seed_page_chunk(
        repo,
        source_id=source_id,
        source_version_id=active_version_id,
        canonical_url="https://example.com/docs/pricing",
        text=chunk_text,
        fetched_at=_FETCHED_AT,
        is_member=True,
    )

    resp = editor.post(f"{_BASE}/retrieval-preview", json={"query": chunk_text})
    assert resp.status_code == 200, resp.text
    chunks = resp.json()["chunks"]
    matching = [c for c in chunks if c["text"] == chunk_text]
    assert len(matching) == 1, chunks
    chunk = matching[0]
    assert chunk["page"] == {
        "canonical_url": "https://example.com/docs/pricing",
        "page_version_id": str(page_version.id),
        "fetched_at": page_version.fetched_at.isoformat(),
    }


class _MalformedProvenanceRepository(FakeKnowledgeRepository):
    """Advisory finding on review: the route asserted only
    `page_fetched_at is not None` before building `page`, so a row that
    somehow has `page_version_id`/`page_fetched_at` set but
    `page_canonical_url` still `None` would have serialized
    `"canonical_url": null` inside `page` — a null *inside* the object,
    which is a different (and here, unintended) violation from the
    absent-vs-null distinction §15.5 is actually about. `.2`'s real
    `retrieve()` never produces this combination (the three fields are
    always set together), so this double bypasses `retrieve()` entirely
    to hand the route a deliberately inconsistent row and prove the
    guard checks all three fields, not just two of them."""

    def __init__(self, *, malformed_chunk, **kwargs):
        super().__init__(**kwargs)
        self._malformed_chunk = malformed_chunk

    async def retrieve(self, workspace_id, agent_id, embedding, *, limit):
        return [self._malformed_chunk]


def test_page_omitted_when_canonical_url_is_missing_but_other_fields_are_set() -> None:
    from enterprise_support_agent.api.repository import RetrievedChunkRow

    malformed = RetrievedChunkRow(
        chunk_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        source_version_id=uuid.uuid4(),
        ordinal=0,
        text="partial provenance chunk",
        distance=0.0,
        page_canonical_url=None,
        page_version_id=uuid.uuid4(),
        page_fetched_at=_FETCHED_AT,
    )
    repository = _MalformedProvenanceRepository(
        agents=[DEMO_AGENT], memberships=_memberships(), malformed_chunk=malformed
    )
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    editor = _editor(app)

    resp = editor.post(f"{_BASE}/retrieval-preview", json={"query": "partial provenance chunk"})
    assert resp.status_code == 200, resp.text
    chunks = resp.json()["chunks"]
    assert len(chunks) == 1
    assert "page" not in chunks[0], chunks[0]


def test_file_and_text_chunks_carry_no_page_key() -> None:
    app, repo = _app_and_repo()
    editor = _editor(app)
    plain_text = "the quick brown fox jumps over the lazy dog"
    _create_and_train(editor, content=plain_text, title="Plain Text Doc")

    resp = editor.post(f"{_BASE}/retrieval-preview", json={"query": plain_text})
    assert resp.status_code == 200, resp.text
    chunks = resp.json()["chunks"]
    assert len(chunks) >= 1
    for chunk in chunks:
        assert "page" not in chunk, chunk


def test_provenance_never_leaks_a_non_active_page_version() -> None:
    app, repo = _app_and_repo()
    editor = _editor(app)
    source_id = uuid.UUID(_create_and_train(editor, title="Two Snapshots"))
    old_version_id = repo._sources[source_id].active_version_id
    assert old_version_id is not None

    stale_url = "https://example.com/docs/removed-page"
    stale_text = "this page will be removed from the next snapshot entirely"
    _seed_page_chunk(
        repo,
        source_id=source_id,
        source_version_id=old_version_id,
        canonical_url=stale_url,
        text=stale_text,
        fetched_at=_OLDER_FETCHED_AT,
        is_member=True,
        ordinal=50,
    )

    # Roll a new active snapshot for this source. The stale page is never
    # added as a member of it — simulating a page that vanished from the
    # site between crawls (§15.4: tombstoning is membership absence).
    new_version = asyncio.run(
        repo.append_source_version(
            WORKSPACE_ID,
            AGENT_ID,
            source_id,
            content="fresh content for the new snapshot",
            qa=None,
            actor_user_id=EDITOR_USER_ID,
            reason="resync",
            request_id=str(uuid.uuid4()),
        )
    )
    assert new_version is not None
    job = asyncio.run(
        repo.create_ingestion_job(
            WORKSPACE_ID,
            AGENT_ID,
            source_id,
            request_id=str(uuid.uuid4()),
            actor_user_id=EDITOR_USER_ID,
            max_attempts=3,
            queue="default",
        )
    )
    claimed = asyncio.run(
        repo.claim_job(job.id, lease_owner="test-worker", lease_seconds=300, queue=job.queue)
    )
    assert claimed is not None
    activated = asyncio.run(
        repo.activate_version(
            WORKSPACE_ID,
            source_id,
            new_version.id,
            expected_previous=old_version_id,
            actor_user_id=EDITOR_USER_ID,
            request_id=str(uuid.uuid4()),
            job_id=claimed.job.id,
            lease_owner="test-worker",
        )
    )
    assert activated, "sanity: activation must succeed to build a genuinely new active snapshot"
    new_active_id = repo._sources[source_id].active_version_id
    assert new_active_id == new_version.id

    resp = editor.post(f"{_BASE}/retrieval-preview", json={"query": stale_text})
    assert resp.status_code == 200, resp.text
    body = resp.text
    assert stale_url not in body
    assert all("page" not in c for c in resp.json()["chunks"] if c["text"] != stale_text)
    assert stale_text not in [c["text"] for c in resp.json()["chunks"]]
