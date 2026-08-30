"""TASK-0015.3 — differential reuse (`docs/specs/phase2-contracts.md`
§15.3, ADR 0042).

The three claims here are the ones the whole snapshot model exists for:
an unchanged page is reused by reference and re-embeds nothing, a changed
page produces a new page version and new chunks, and a page that has gone
from the site simply never appears in the new snapshot.

The doubles come from `tests/api/test_url_crawl.py` rather than being
re-declared: the two files exercise one module, and a second copy of the
repository double would be free to drift from the first. Offline, plain
`def test_...()` + `asyncio.run(...)`, no pytest-asyncio.
"""
from __future__ import annotations

import asyncio
import uuid

from enterprise_support_agent.knowledge.url_crawl import PageStatus
from tests.api.test_url_crawl import (
    START,
    CrawlRepositoryDouble,
    FakeFetcher,
    SpyEmbeddingProvider,
    crawl,
    html_page,
    ok_response,
    one_source_fixture,
)


async def _seed_active_page(
    repository: CrawlRepositoryDouble,
    canonical_url: str,
    *,
    content: str,
    content_sha256: str,
    chunk_texts: tuple[str, ...] = ("chunk-a", "chunk-b"),
) -> uuid.UUID:
    """Put `canonical_url` into the source's ACTIVE snapshot with a page
    version carrying `content_sha256`, plus the chunk rows a reuse would
    copy by reference. Returns the page version id."""
    page = await repository.upsert_page(
        repository.workspace_id, repository.agent_id, repository.source.id, canonical_url=canonical_url, now=START
    )
    page_version = await repository.insert_page_version(
        page.id,
        fetched_at=START,
        http_status=200,
        content_sha256=content_sha256,
        content=content,
        byte_size=len(content.encode("utf-8")),
    )
    repository.active_page_versions[canonical_url] = page_version.id
    await repository.stage_page_chunks(
        repository.source.active_version_id or uuid.uuid4(),
        page_version.id,
        [(text, [0.5] * 64) for text in chunk_texts],
        workspace_id=repository.workspace_id,
        agent_id=repository.agent_id,
        source_id=repository.source.id,
    )
    return page_version.id


def test_equal_content_sha256_reuses_the_existing_page_version() -> None:
    """§15.3 first bullet: "the new snapshot gets a membership row only,
    pointing at the EXISTING `knowledge_page_versions` row. No content row
    is written. … Nothing is re-embedded."

    Three negatives are asserted, because this test is the easiest in the
    task to write vacuously:
    1. no new `knowledge_page_versions` row was inserted;
    2. the embedding provider was never called (a spy that RAISES on
       `embed` is the oracle — a spy that merely records could be
       satisfied by an implementation that embeds and discards);
    3. the chunks were copied by reference against the existing page
       version id.

    The raw bytes DIFFER between the two crawls (the HTML comment carries
    a timestamp) while the extracted text is identical — which is the
    whole point of hashing sanitized text rather than bytes (§15.3). If
    the hash were over bytes this test would go red.
    """
    seed = "https://example.com/"

    async def _run() -> None:
        repository, job, _ = one_source_fixture({}, seed_urls=[seed], active_version_id=uuid.uuid4())
        # The first crawl's extracted text, hashed exactly as the crawl
        # will hash it.
        import hashlib

        from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize

        extracted = sanitize("stable documentation body")
        existing_id = await _seed_active_page(
            repository,
            seed,
            content=extracted,
            content_sha256=hashlib.sha256(extracted.encode("utf-8")).hexdigest(),
        )
        page_versions_before = set(repository.page_versions)

        fetcher = FakeFetcher(
            {seed: ok_response(seed, html_page("stable documentation body", comment="rendered 2026-08-30T12:00:00Z"))}
        )
        spy = SpyEmbeddingProvider(forbidden=True)
        result = await crawl(repository, job, fetcher, embedding_provider=spy)

        assert set(repository.page_versions) == page_versions_before, (
            "an unchanged page must not insert a new knowledge_page_versions row"
        )
        assert result.reused == 1 and result.fetched == 0
        assert [outcome.status for outcome in result.pages] == [PageStatus.REUSED]
        assert (result.source_version_id, existing_id) in {
            (sv, pv) for sv, pv, _ in repository.members
        }, "the new snapshot must carry a membership row for the EXISTING page version"
        assert repository.copied_by_reference == [(result.source_version_id, existing_id)]
        assert "stage_page_chunks" not in repository.calls[repository.calls.index("append_source_version") :]

    asyncio.run(_run())


def test_changed_content_creates_a_new_page_version_and_new_chunks() -> None:
    """§15.3 second bullet: "a new `knowledge_page_versions` row is
    written, the page is chunked, and only those chunks are embedded".

    The page IDENTITY is not duplicated — `upsert_page` is idempotent on
    `(source_id, canonical_url)` — and the old page version survives
    (§15.2: a page version is never deleted, so the previous snapshot's
    membership rows cannot dangle)."""
    seed = "https://example.com/"

    async def _run() -> None:
        repository, job, _ = one_source_fixture({}, seed_urls=[seed], active_version_id=uuid.uuid4())
        old_id = await _seed_active_page(
            repository, seed, content="the old body", content_sha256="a-different-sha"
        )

        fetcher = FakeFetcher({seed: ok_response(seed, html_page("the NEW body"))})
        spy = SpyEmbeddingProvider()
        result = await crawl(repository, job, fetcher, embedding_provider=spy)

        assert result.fetched == 1 and result.reused == 0
        assert [outcome.status for outcome in result.pages] == [PageStatus.NEW]
        assert len(repository.page_versions) == 2, "a changed page must insert exactly one new page version"
        assert old_id in repository.page_versions, "§15.2: a page version is never deleted"
        assert len(repository.pages) == 1, "the page IDENTITY row must not be duplicated"

        new_id = next(pv for pv in repository.page_versions if pv != old_id)
        assert (result.source_version_id, new_id) in {(sv, pv) for sv, pv, _ in repository.members}
        assert spy.calls, "a changed page must be embedded"
        assert repository.copied_by_reference == [], "a changed page must not be copied by reference"
        new_chunks = [c for c in repository.chunks if c.source_version_id == result.source_version_id]
        assert new_chunks and all(c.page_version_id == new_id for c in new_chunks), (
            "every chunk staged for a changed page must carry that page version id (§15.4/§15.5)"
        )

    asyncio.run(_run())


def test_page_removed_from_the_site_is_absent_from_the_new_snapshot() -> None:
    """§15.4, and the brief's "Pages removed from the site need no action
    at all": a page that is no longer reachable is never fetched, so it
    gets no membership row in the new snapshot, so activation makes it
    unretrievable. That IS the tombstone mechanism.

    `tombstoned_at` is set for the UI, and this test pins that it is a
    CONSEQUENCE of the missing membership row rather than the cause: the
    membership assertion below would hold even if the tombstone sweep did
    nothing at all."""
    kept = "https://example.com/kept"
    removed = "https://example.com/removed"

    async def _run() -> None:
        repository, job, _ = one_source_fixture({}, seed_urls=[kept], active_version_id=uuid.uuid4())
        kept_id = await _seed_active_page(repository, kept, content="kept body", content_sha256="kept-sha")
        removed_id = await _seed_active_page(
            repository, removed, content="removed body", content_sha256="removed-sha"
        )

        # The new crawl's frontier contains only `kept` — `removed` is not
        # linked, not in the sitemap, and is therefore never fetched.
        fetcher = FakeFetcher({kept: ok_response(kept, html_page("kept body v2"))})
        result = await crawl(repository, job, fetcher)

        assert removed not in fetcher.requested, "a removed page must never be fetched"
        members = {pv for sv, pv, _ in repository.members if sv == result.source_version_id}
        assert removed_id not in members, "a removed page must have NO membership row in the new snapshot"
        assert kept_id in members or any(
            repository.page_versions[pv].page_id == repository.pages[kept].id for pv in members
        )
        assert repository.pages[removed].tombstoned_at is not None, "the UI hint is still written"
        assert repository.pages[kept].tombstoned_at is None, "a page that came back is no longer gone"

    asyncio.run(_run())
