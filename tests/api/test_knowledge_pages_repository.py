"""The URL-snapshot repository surface (TASK-0015, `docs/specs/
phase2-contracts.md` §15.1–§15.4 and §15.9, ADR 0042).

Six claims. Five are database facts and run against the real compose
Postgres through `infra_repository`; the sixth is structural and runs
offline.

- **Page identity is idempotent** on `(source_id, canonical_url)` — two
  crawl workers racing on the same URL must produce one page row and no
  500, which is a `ON CONFLICT ... DO UPDATE ... RETURNING` property, not
  a check-then-insert one (this repo has a recorded TOCTOU of exactly that
  shape — see the connections-per-call note in `CLAUDE.md`).
- **Reuse re-embeds nothing** (§15.3). Asserted on both halves: the copied
  embedding vectors are identical to the originals element for element,
  *and* constructing an embedding provider during the copy raises. A test
  that only compared vectors would pass against an implementation that
  re-embedded deterministic text and got the same numbers back — which is
  exactly the implementation §15.3 rejects, because the identity would
  vanish the moment the provider or model changed.
- **Retrieval admits a chunk only when its page version is a member of the
  active snapshot, or it has no page at all** (§15.4). The `IS NULL` arm
  is asserted alongside the membership arm in one test on purpose: it is
  the single highest-probability silent regression in this task, and a
  test that only checked URL chunks would stay green while every text,
  Q&A and file source vanished from retrieval.
- **Tombstoning is membership absence** (§15.4). Both halves again: the
  chunk stops being returned, *and* the old chunk, page and page-version
  rows are still present and byte-identical afterwards. Asserting only the
  first half passes for a `DELETE`-based implementation, which is what
  ADR 0042 rejects.
- **Backoff lives in one place** (§15.9), including the fourth consecutive
  failure staying at 24 h rather than indexing off the end of the list.
- **The fake implements every new Protocol method.** Checked against an
  explicit, frozen list of names rather than a set derived from the
  Protocol, so it cannot pass vacuously while both sides are empty
  (EXP-0006).

Conventions as `test_blob_reconciler_proofs.py`: `infra_repository` as an
async context manager entered inside the caller's own `asyncio.run(...)`
(pools are loop-bound), one throwaway workspace per test via
`infra_workspace`, plain `def test_...`.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge import embedding_deterministic
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import (
    AsyncpgWorkspaceAgentRepository,
    WorkspaceAgentRepository,
)

from ._knowledge_fake_repository import FakeKnowledgeRepository
from .conftest import infra_repository

# Every Protocol method TASK-0015 adds. An explicit list, not a set
# derived from `WorkspaceAgentRepository`: deriving it would make
# `test_fake_repository_satisfies_every_new_protocol_method` pass
# vacuously at RED, when neither the Protocol nor the fake has any of
# them (EXP-0006 — a structural test must fail on ABSENCE).
NEW_PROTOCOL_METHODS = (
    "upsert_page",
    "get_active_page_version",
    "insert_page_version",
    "add_snapshot_member",
    "copy_chunks_by_reference",
    "record_sync_outcome",
    "enqueue_agent_syncs",
    "get_source_sync_state",
    "tombstone_pages_absent_from",
    "record_job_progress",
    "stage_page_chunks",
)


# The minimum §14.9 shape. Migration 0011 pairs it with source_type='url',
# so every url fixture in this task has to say what it would crawl.
CRAWL_CONFIG = '{"seed_urls": ["https://example.invalid/"]}'


def _vector(seed: float) -> list[float]:
    return [round(seed + i * 0.001, 6) for i in range(64)]


def _literal(values: list[float]) -> str:
    return "[" + ",".join(repr(v) for v in values) + "]"


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
        agent_id,
        workspace_id,
        f"infra-test-agent-{agent_id}",
    )
    return agent_id


async def _insert_source(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_type: str = "url",
    schedule_enabled: bool = True,
) -> uuid.UUID:
    source_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO knowledge_sources "
        "(id, workspace_id, agent_id, source_type, title, schedule_enabled, crawl_config) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)",
        source_id,
        workspace_id,
        agent_id,
        source_type,
        f"{source_type} source",
        schedule_enabled,
        # 0011's ck_knowledge_sources_crawl_config_pairs_with_url: a url
        # source always carries a config and a non-url source never does.
        CRAWL_CONFIG if source_type == "url" else None,
    )
    return source_id


async def _insert_version(
    connection: asyncpg.Connection,
    *,
    source_id: uuid.UUID,
    user_id: uuid.UUID,
    version: int,
    status: str = "staged",
) -> uuid.UUID:
    version_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO knowledge_source_versions "
        "(id, source_id, version, content_sha256, content, status, created_by) "
        "VALUES ($1, $2, $3, $4, '', $5, $6)",
        version_id,
        source_id,
        version,
        hashlib.sha256(f"{source_id}:{version}".encode("utf-8")).hexdigest(),
        status,
        user_id,
    )
    return version_id


async def _set_active(connection: asyncpg.Connection, source_id: uuid.UUID, version_id: uuid.UUID) -> None:
    await connection.execute(
        "UPDATE knowledge_sources SET active_version_id = $1 WHERE id = $2", version_id, source_id
    )


async def _insert_chunk(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    source_version_id: uuid.UUID,
    ordinal: int,
    text: str,
    embedding: list[float],
    page_version_id: uuid.UUID | None,
) -> uuid.UUID:
    chunk_id = uuid.uuid4()
    await connection.execute(
        """
        INSERT INTO knowledge_chunks
            (id, workspace_id, agent_id, source_id, source_version_id, ordinal, text, embedding, page_version_id)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::vector, $9)
        """,
        chunk_id,
        workspace_id,
        agent_id,
        source_id,
        source_version_id,
        ordinal,
        text,
        _literal(embedding),
        page_version_id,
    )
    return chunk_id


# ---------------------------------------------------------------------------
# §15.1 — page identity
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_upsert_page_is_idempotent_on_source_and_canonical_url(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Called twice — and called twice CONCURRENTLY, the two-crawl-workers
    case — `upsert_page` returns the same page id and never raises. The
    concurrent half is the point: a check-then-insert would let both
    callers see "no row" and one of them would take a unique violation."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id = await _insert_source(
                connection, workspace_id=infra_workspace["workspace_id"], agent_id=agent_id
            )
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        later = now + timedelta(hours=1)
        async with infra_repository(infra_settings) as repo:
            first = await repo.upsert_page(
                infra_workspace["workspace_id"],
                agent_id,
                source_id,
                canonical_url="https://example.invalid/docs",
                now=now,
            )
            second = await repo.upsert_page(
                infra_workspace["workspace_id"],
                agent_id,
                source_id,
                canonical_url="https://example.invalid/docs",
                now=later,
            )
            assert second.id == first.id
            assert second.first_seen_at == first.first_seen_at, "first_seen_at is fixed for the life of the page"
            assert second.canonical_url == "https://example.invalid/docs"

            racers = await asyncio.gather(
                *[
                    repo.upsert_page(
                        infra_workspace["workspace_id"],
                        agent_id,
                        source_id,
                        canonical_url="https://example.invalid/raced",
                        now=now,
                    )
                    for _ in range(4)
                ]
            )
            assert len({r.id for r in racers}) == 1, "four concurrent upserts produced more than one page row"

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            count = await connection.fetchval(
                "SELECT count(*) FROM knowledge_pages WHERE source_id = $1", source_id
            )
            assert count == 2
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §15.3 — reuse copies by reference and re-embeds nothing
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_copy_chunks_by_reference_re_embeds_nothing(
    infra_workspace: dict[str, uuid.UUID],
    infra_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both halves of §15.3's guarantee. The copied rows carry the same
    `page_version_id`, the same text and element-for-element identical
    embeddings; and constructing any embedding provider during the copy
    raises, so the identity cannot have come from re-running a
    deterministic embedder over the same text."""

    def _forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("copy_chunks_by_reference constructed an embedding provider (§15.3)")

    monkeypatch.setattr(embedding_deterministic, "DeterministicEmbeddingProvider", _forbidden)
    monkeypatch.setattr(embedding_deterministic, "select_embedding_provider", _forbidden)

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            old_snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            new_snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=2
            )
            await _set_active(connection, source_id, old_snapshot)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            page = await repo.upsert_page(
                workspace_id, agent_id, source_id, canonical_url="https://example.invalid/p", now=now
            )
            page_version = await repo.insert_page_version(
                page.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"unchanged body").hexdigest(),
                content="unchanged body",
                byte_size=14,
            )
            await repo.add_snapshot_member(old_snapshot, page_version.id, ordinal=0)

            connection = await asyncpg.connect(infra_settings.database_url)
            try:
                for ordinal, seed in ((0, 0.5), (1, 0.25)):
                    await _insert_chunk(
                        connection,
                        workspace_id=workspace_id,
                        agent_id=agent_id,
                        source_id=source_id,
                        source_version_id=old_snapshot,
                        ordinal=ordinal,
                        text=f"chunk {ordinal}",
                        embedding=_vector(seed),
                        page_version_id=page_version.id,
                    )
            finally:
                await connection.close()

            # The unchanged page is reused into the new snapshot: a
            # membership row and a by-reference chunk copy, no new content.
            await repo.add_snapshot_member(new_snapshot, page_version.id, ordinal=0)
            copied = await repo.copy_chunks_by_reference(new_snapshot, page_version.id)
            assert copied == 2

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            old_rows = await connection.fetch(
                "SELECT ordinal, text, embedding::text AS embedding, page_version_id FROM knowledge_chunks "
                "WHERE source_version_id = $1 ORDER BY ordinal",
                old_snapshot,
            )
            new_rows = await connection.fetch(
                "SELECT ordinal, text, embedding::text AS embedding, page_version_id FROM knowledge_chunks "
                "WHERE source_version_id = $1 ORDER BY ordinal",
                new_snapshot,
            )
            assert len(new_rows) == 2
            assert [r["text"] for r in new_rows] == [r["text"] for r in old_rows]
            assert [r["embedding"] for r in new_rows] == [r["embedding"] for r in old_rows], (
                "copied embeddings are not identical — the vectors round-tripped through Python or were recomputed"
            )
            assert {r["page_version_id"] for r in new_rows} == {page_version.id}, (
                "§15.3: a reused page's copied chunks point at the SAME page version"
            )
            # Exactly one content row exists for this page: reuse writes a
            # membership row, never a second knowledge_page_versions row.
            content_rows = await connection.fetchval(
                "SELECT count(*) FROM knowledge_page_versions WHERE page_id = $1", page.id
            )
            assert content_rows == 1
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_concurrent_copy_chunks_by_reference_into_one_snapshot_do_not_collide(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """A crawl reuses many pages and runs up to `KNOWLEDGE_CRAWL_CONCURRENCY`
    of them at a time, so two `copy_chunks_by_reference` calls into the
    SAME target snapshot overlap by construction.

    `knowledge_chunks` carries `UNIQUE (source_version_id, ordinal)` and
    the copy numbers its rows from one past the target's current highest
    ordinal — so two callers that both read that maximum before either
    commits compute the same base and one dies with a unique violation.
    That is a read-then-write race, the recorded defect class in this
    repository, and the frozen signature gives `.3` no way to see the
    hazard: it must be closed here, not by asking every caller to
    serialise."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            old_snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            new_snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=2
            )
            await _set_active(connection, source_id, old_snapshot)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            page_versions: list[uuid.UUID] = []
            ordinal = 0
            for index in range(4):
                page = await repo.upsert_page(
                    workspace_id,
                    agent_id,
                    source_id,
                    canonical_url=f"https://example.invalid/concurrent-{index}",
                    now=now,
                )
                version = await repo.insert_page_version(
                    page.id,
                    fetched_at=now,
                    http_status=200,
                    content_sha256=hashlib.sha256(f"body {index}".encode("utf-8")).hexdigest(),
                    content=f"body {index}",
                    byte_size=6,
                )
                await repo.add_snapshot_member(old_snapshot, version.id, ordinal=index)
                await repo.add_snapshot_member(new_snapshot, version.id, ordinal=index)
                page_versions.append(version.id)

                connection = await asyncpg.connect(infra_settings.database_url)
                try:
                    for _ in range(2):
                        await _insert_chunk(
                            connection,
                            workspace_id=workspace_id,
                            agent_id=agent_id,
                            source_id=source_id,
                            source_version_id=old_snapshot,
                            ordinal=ordinal,
                            text=f"page {index} chunk {ordinal}",
                            embedding=_vector(0.5),
                            page_version_id=version.id,
                        )
                        ordinal += 1
                finally:
                    await connection.close()

            copied = await asyncio.gather(
                *[repo.copy_chunks_by_reference(new_snapshot, pv) for pv in page_versions]
            )
            assert copied == [2, 2, 2, 2]

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            ordinals = await connection.fetch(
                "SELECT ordinal FROM knowledge_chunks WHERE source_version_id = $1 ORDER BY ordinal",
                new_snapshot,
            )
            values = [r["ordinal"] for r in ordinals]
            assert len(values) == 8
            assert len(set(values)) == 8, f"copied chunks collided on ordinal: {values}"
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §15.4 — retrieval and the active snapshot
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_retrieve_returns_only_chunks_in_the_active_snapshot(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Three chunks, one query. A text chunk (`page_version_id IS NULL`)
    must come back; a URL chunk whose page version IS a member of the
    active snapshot must come back, carrying its page provenance; a URL
    chunk whose page version is NOT a member must not. Dropping the
    `IS NULL` arm of the membership predicate removes every non-URL source
    from retrieval and this test is what catches it."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)

            text_source = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id, source_type="text"
            )
            text_version = await _insert_version(
                connection, source_id=text_source, user_id=infra_workspace["user_id"], version=1
            )
            await _set_active(connection, text_source, text_version)
            await _insert_chunk(
                connection,
                workspace_id=workspace_id,
                agent_id=agent_id,
                source_id=text_source,
                source_version_id=text_version,
                ordinal=0,
                text="pasted text chunk",
                embedding=_vector(0.5),
                page_version_id=None,
            )

            url_source = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            url_version = await _insert_version(
                connection, source_id=url_source, user_id=infra_workspace["user_id"], version=1
            )
            await _set_active(connection, url_source, url_version)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            member_page = await repo.upsert_page(
                workspace_id, agent_id, url_source, canonical_url="https://example.invalid/in", now=now
            )
            member_version = await repo.insert_page_version(
                member_page.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"in").hexdigest(),
                content="in",
                byte_size=2,
            )
            await repo.add_snapshot_member(url_version, member_version.id, ordinal=0)

            stray_page = await repo.upsert_page(
                workspace_id, agent_id, url_source, canonical_url="https://example.invalid/out", now=now
            )
            stray_version = await repo.insert_page_version(
                stray_page.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"out").hexdigest(),
                content="out",
                byte_size=3,
            )
            # deliberately NOT added as a member of url_version

            connection = await asyncpg.connect(infra_settings.database_url)
            try:
                for ordinal, page_version_id, text in (
                    (0, member_version.id, "member chunk"),
                    (1, stray_version.id, "non-member chunk"),
                ):
                    await _insert_chunk(
                        connection,
                        workspace_id=workspace_id,
                        agent_id=agent_id,
                        source_id=url_source,
                        source_version_id=url_version,
                        ordinal=ordinal,
                        text=text,
                        embedding=_vector(0.5),
                        page_version_id=page_version_id,
                    )
            finally:
                await connection.close()

            rows = await repo.retrieve(workspace_id, agent_id, _vector(0.5), limit=50)

        texts = {r.text for r in rows}
        assert "pasted text chunk" in texts, (
            "a chunk with page_version_id IS NULL was dropped — the membership EXISTS is missing its IS NULL arm"
        )
        assert "member chunk" in texts
        assert "non-member chunk" not in texts, "a page version outside the active snapshot was retrieved"

        by_text = {r.text: r for r in rows}
        assert by_text["member chunk"].page_canonical_url == "https://example.invalid/in"
        assert by_text["member chunk"].page_version_id == member_version.id
        assert by_text["member chunk"].page_fetched_at is not None
        assert by_text["pasted text chunk"].page_canonical_url is None
        assert by_text["pasted text chunk"].page_version_id is None
        assert by_text["pasted text chunk"].page_fetched_at is None

    asyncio.run(_run())


@pytest.mark.infra
def test_a_page_absent_from_the_new_snapshot_stops_being_retrievable_without_row_mutation(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§15.4's tombstone rule, both halves. After the source activates a
    new snapshot that omits a page, that page's chunk is no longer
    returned — AND every row it lived in (the chunk, the page, the page
    version) is still present and byte-identical. A `DELETE`-based
    implementation passes the first half and fails the second, and it is
    the implementation ADR 0042 rejects."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            snapshot_a = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            snapshot_b = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=2
            )
            await _set_active(connection, source_id, snapshot_a)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            gone = await repo.upsert_page(
                workspace_id, agent_id, source_id, canonical_url="https://example.invalid/gone", now=now
            )
            gone_version = await repo.insert_page_version(
                gone.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"gone body").hexdigest(),
                content="gone body",
                byte_size=9,
            )
            await repo.add_snapshot_member(snapshot_a, gone_version.id, ordinal=0)

            connection = await asyncpg.connect(infra_settings.database_url)
            try:
                chunk_id = await _insert_chunk(
                    connection,
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    source_id=source_id,
                    source_version_id=snapshot_a,
                    ordinal=0,
                    text="soon to vanish",
                    embedding=_vector(0.5),
                    page_version_id=gone_version.id,
                )
                before = await connection.fetchrow(
                    "SELECT md5(c::text) AS chunk, md5(pv::text) AS page_version, md5(p::text) AS page "
                    "FROM knowledge_chunks c, knowledge_page_versions pv, knowledge_pages p "
                    "WHERE c.id = $1 AND pv.id = $2 AND p.id = $3",
                    chunk_id,
                    gone_version.id,
                    gone.id,
                )
            finally:
                await connection.close()

            found = await repo.retrieve(workspace_id, agent_id, _vector(0.5), limit=50)
            assert "soon to vanish" in {r.text for r in found}

            # Snapshot B is the site after the page was removed: it has no
            # membership row for that page version at all.
            connection = await asyncpg.connect(infra_settings.database_url)
            try:
                await _set_active(connection, source_id, snapshot_b)
            finally:
                await connection.close()

            tombstoned = await repo.tombstone_pages_absent_from(source_id, snapshot_b, now=now)
            assert tombstoned == 1

            after_rows = await repo.retrieve(workspace_id, agent_id, _vector(0.5), limit=50)
            assert "soon to vanish" not in {r.text for r in after_rows}

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            after = await connection.fetchrow(
                "SELECT md5(c::text) AS chunk, md5(pv::text) AS page_version "
                "FROM knowledge_chunks c, knowledge_page_versions pv WHERE c.id = $1 AND pv.id = $2",
                chunk_id,
                gone_version.id,
            )
            assert after is not None, "the chunk or page version row was DELETED — §15.4 destroys no history"
            assert before is not None
            assert after["chunk"] == before["chunk"], "the chunk row was mutated"
            assert after["page_version"] == before["page_version"], "the page version row was mutated"
            # tombstoned_at IS the one field on knowledge_pages that may
            # change — and §15.4 is explicit it is a UI hint that never
            # gates retrieval, which the two retrieve() calls above prove.
            tombstone = await connection.fetchval(
                "SELECT tombstoned_at FROM knowledge_pages WHERE id = $1", gone.id
            )
            assert tombstone is not None
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_a_ui_set_tombstoned_at_does_not_change_retrieval(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """The other side of the tombstone rule, and the one that is easy to
    get wrong later rather than now.

    §15.4 states as a PROHIBITION, not an omission, that
    `knowledge_pages.tombstoned_at` never gates retrieval and that no
    query in the retrieval path may read it. Membership and the flag are
    two representations of one fact, so a design where a UI-set
    `tombstoned_at` could hide a page that IS in the active snapshot is a
    split brain: the page would be present by membership and absent by
    flag with no rule saying which wins. Membership wins, always.

    So: tombstone a page that is still a member — the state a careless UI
    write, or a stale tombstone from a sync where the page briefly 404'd
    and came back, actually produces — and assert its chunks are still
    returned, with their provenance intact.

    This pins behaviour that is already correct; it cannot go from red to
    green. Its non-vacuity was checked by falsification instead: adding
    `AND p.tombstoned_at IS NULL` to `retrieve()`'s WHERE clause turns it
    red (`assert 'still a member' in set()`) while every other test in
    this module stays green — i.e. this is the only test that catches
    exactly that mistake."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            await _set_active(connection, source_id, snapshot)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            page = await repo.upsert_page(
                workspace_id, agent_id, source_id, canonical_url="https://example.invalid/live", now=now
            )
            page_version = await repo.insert_page_version(
                page.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"live body").hexdigest(),
                content="live body",
                byte_size=9,
            )
            await repo.add_snapshot_member(snapshot, page_version.id, ordinal=0)

            connection = await asyncpg.connect(infra_settings.database_url)
            try:
                await _insert_chunk(
                    connection,
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    source_id=source_id,
                    source_version_id=snapshot,
                    ordinal=0,
                    text="still a member",
                    embedding=_vector(0.5),
                    page_version_id=page_version.id,
                )
                # The UI (or a stale tombstone from a sync where the page
                # briefly 404'd) marks the page gone while it is still a
                # member of the active snapshot.
                await connection.execute(
                    "UPDATE knowledge_pages SET tombstoned_at = $1 WHERE id = $2", now, page.id
                )
                stored = await connection.fetchval(
                    "SELECT tombstoned_at FROM knowledge_pages WHERE id = $1", page.id
                )
                assert stored is not None, "the fixture did not actually set tombstoned_at"
            finally:
                await connection.close()

            rows = await repo.retrieve(workspace_id, agent_id, _vector(0.5), limit=50)

        by_text = {r.text: r for r in rows}
        assert "still a member" in by_text, (
            "a tombstoned page that is STILL a member of the active snapshot stopped being "
            "retrievable — retrieval is reading tombstoned_at, which §15.4 forbids"
        )
        assert by_text["still a member"].page_canonical_url == "https://example.invalid/live"
        assert by_text["still a member"].page_version_id == page_version.id

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §15.9 — one backoff path
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_record_sync_outcome_backs_off_one_four_twentyfour_hours(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """1 h, 4 h, 24 h — and a FOURTH consecutive failure that stays at
    24 h rather than indexing off the end of the list. Then a success,
    which resets the counter, clears `last_sync_error` and schedules
    `now + schedule_hours`. `now` is passed in at every call (EXP-0013):
    if the implementation read the clock itself these assertions could not
    be exact."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
        finally:
            await connection.close()

        now = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        async with infra_repository(infra_settings) as repo:
            expected = [timedelta(hours=1), timedelta(hours=4), timedelta(hours=24), timedelta(hours=24)]
            for attempt, delta in enumerate(expected, start=1):
                await repo.record_sync_outcome(
                    source_id, now=now, ok=False, error="page_fetch_failed", schedule_hours=6
                )
                state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
                assert state is not None
                assert state.consecutive_sync_failures == attempt
                assert state.last_sync_error == "page_fetch_failed"
                assert state.next_sync_at == now + delta, (
                    f"failure {attempt}: expected +{delta}, got {state.next_sync_at} (base {now})"
                )

            await repo.record_sync_outcome(source_id, now=now, ok=True, error=None, schedule_hours=6)
            state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
            assert state is not None
            assert state.consecutive_sync_failures == 0
            assert state.last_sync_error is None
            assert state.next_sync_at == now + timedelta(hours=6)

    asyncio.run(_run())


@pytest.mark.infra
def test_get_source_sync_state_counts_the_active_snapshots_pages(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """`page_count` is the membership count of the ACTIVE snapshot (not
    every page the source has ever seen) and `tombstoned_count` is the
    number of this source's pages carrying a `tombstoned_at` — the two
    numbers TASK-0016 renders. Two pages exist; one is a member of the
    active snapshot, one is not and has been tombstoned."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            await _set_active(connection, source_id, snapshot)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            kept = await repo.upsert_page(
                workspace_id, agent_id, source_id, canonical_url="https://example.invalid/kept", now=now
            )
            kept_version = await repo.insert_page_version(
                kept.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"kept").hexdigest(),
                content="kept",
                byte_size=4,
            )
            await repo.add_snapshot_member(snapshot, kept_version.id, ordinal=0)

            dropped = await repo.upsert_page(
                workspace_id, agent_id, source_id, canonical_url="https://example.invalid/dropped", now=now
            )
            await repo.insert_page_version(
                dropped.id,
                fetched_at=now,
                http_status=200,
                content_sha256=hashlib.sha256(b"dropped").hexdigest(),
                content="dropped",
                byte_size=7,
            )
            await repo.tombstone_pages_absent_from(source_id, snapshot, now=now)

            state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
            assert state is not None
            assert state.page_count == 1
            assert state.tombstoned_count == 1
            assert state.source_type == "url"
            assert state.schedule_hours == 24

            other_workspace = uuid.uuid4()
            assert await repo.get_source_sync_state(other_workspace, agent_id, source_id) is None

    asyncio.run(_run())


@pytest.mark.infra
def test_enqueue_agent_syncs_covers_url_sources_once_and_reports_already_queued(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§15.6's fan-out: one `source_sync` row per enabled URL source of
    the agent, files and disabled sources excluded, and a source that
    already has an open job reported in `already_queued` rather than
    re-enqueued. Called twice: the second call must enqueue nothing and
    report every source as already queued — the idempotency §15.6
    requires, enforced by `0008`'s partial unique index rather than by a
    check-then-insert."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            url_a = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            url_b = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            file_source = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id, source_type="file"
            )
            disabled = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            await connection.execute(
                "UPDATE knowledge_sources SET disabled_at = now() WHERE id = $1", disabled
            )
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            first = await repo.enqueue_agent_syncs(
                workspace_id,
                agent_id,
                max_attempts=3,
                queue="task-0015-test",
                requested_by=infra_workspace["user_id"],
                request_id=f"req-{uuid.uuid4().hex[:8]}",
            )
            assert len(first.enqueued) == 2
            assert first.already_queued == []

            second = await repo.enqueue_agent_syncs(
                workspace_id,
                agent_id,
                max_attempts=3,
                queue="task-0015-test",
                requested_by=infra_workspace["user_id"],
                request_id=f"req-{uuid.uuid4().hex[:8]}",
            )
            assert second.enqueued == []
            assert sorted(second.already_queued) == sorted([url_a, url_b])

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await connection.fetch(
                "SELECT source_id, kind, status FROM ingestion_jobs WHERE source_id = ANY($1::uuid[])",
                [url_a, url_b, file_source, disabled],
            )
            assert {r["source_id"] for r in rows} == {url_a, url_b}
            assert {r["kind"] for r in rows} == {"source_sync"}
            assert {r["status"] for r in rows} == {"queued"}
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_enqueue_due_source_syncs_excludes_non_url_sources(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§15.7: "Files are never re-synced", and `source_type = 'url'` is
    the mechanism. The pre-existing `enqueue_due_source_syncs` had no
    `source_type` predicate at all, so a scheduled file source WAS being
    enqueued for a crawl. Delete the predicate mentally and this test goes
    red — which is the check `.4`'s reviewer case 4 asks for."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        due = datetime.now(timezone.utc) - timedelta(hours=1)
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            url_source = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            file_source = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id, source_type="file"
            )
            await connection.execute(
                "UPDATE knowledge_sources SET next_sync_at = $1 WHERE id = ANY($2::uuid[])",
                due,
                [url_source, file_source],
            )
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            await repo.enqueue_due_source_syncs(
                now=datetime.now(timezone.utc),
                max_attempts=3,
                queue="task-0015-test",
                requested_by=infra_workspace["user_id"],
            )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            enqueued = await connection.fetch(
                "SELECT source_id FROM ingestion_jobs WHERE source_id = ANY($1::uuid[])",
                [url_source, file_source],
            )
            assert {r["source_id"] for r in enqueued} == {url_source}, (
                "the due set enqueued a non-url source — §15.7's source_type predicate is missing"
            )
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_enqueue_agent_syncs_audits_in_the_same_transaction_as_the_enqueue(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """One `knowledge_source.sync_requested` audit row per request, written
    inside the SAME transaction as the fan-out — the repo-wide rule that
    the audit row and its mutation succeed or fail as one unit
    (`api/repository.py`'s module docstring).

    Atomicity is proven by forcing the enqueue to fail and showing NO
    audit row survives. That is the direction that matters: an audit trail
    claiming a sync was requested when no job was ever created is a lie
    the trail cannot be corrected for later. `ingestion_jobs.requested_by`
    references `users` while `audit_events.actor_user_id` does not, so an
    unknown actor makes the JOB insert raise and leaves the audit write as
    the thing that must be rolled back with it."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            result = await repo.enqueue_agent_syncs(
                workspace_id,
                agent_id,
                max_attempts=3,
                queue="task-0015-audit",
                requested_by=infra_workspace["user_id"],
                request_id="req-sync-1",
            )
            assert len(result.enqueued) == 2

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            events = await connection.fetch(
                "SELECT action, resource_type, resource_id, actor_user_id, request_id, after "
                "FROM audit_events WHERE resource_id = $1 AND action = 'knowledge_source.sync_requested'",
                agent_id,
            )
            assert len(events) == 1, "exactly one audit row per sync REQUEST, not one per enqueued job"
            event = events[0]
            assert event["resource_type"] == "agent", "the request targets the agent, not any one source"
            assert event["actor_user_id"] == infra_workspace["user_id"]
            assert event["request_id"] == "req-sync-1"
            after = event["after"]
            if isinstance(after, str):
                after = json.loads(after)
            assert after == {"enqueued_count": 2, "already_queued_count": 0}
        finally:
            await connection.close()

        # Now the atomicity half: an actor that violates ingestion_jobs'
        # FK to users makes the enqueue raise, and the audit row written
        # earlier in the same transaction must go with it.
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            other_agent = await _insert_agent(connection, workspace_id)
            await _insert_source(connection, workspace_id=workspace_id, agent_id=other_agent)
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await repo.enqueue_agent_syncs(
                    workspace_id,
                    other_agent,
                    max_attempts=3,
                    queue="task-0015-audit",
                    requested_by=uuid.uuid4(),  # no such user
                    request_id="req-sync-doomed",
                )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            orphans = await connection.fetchval(
                "SELECT count(*) FROM audit_events WHERE request_id = $1", "req-sync-doomed"
            )
            assert orphans == 0, (
                "an audit row survived a failed enqueue — the audit write is not in the "
                "same transaction as the fan-out"
            )
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_get_source_carries_crawl_config(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """`KnowledgeSourceRow.crawl_config` — the crawl loop reads its
    `seed_urls` off the source row rather than re-querying, so the column
    has to travel with the row every other read already returns. `None`
    for a non-URL source, and a real dict (not the raw JSON string
    asyncpg hands back for a jsonb column) for a URL source."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            url_source = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            text_source = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id, source_type="text"
            )
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            url_row = await repo.get_source(workspace_id, agent_id, url_source)
            text_row = await repo.get_source(workspace_id, agent_id, text_source)

        assert url_row is not None and text_row is not None
        assert url_row.crawl_config == {"seed_urls": ["https://example.invalid/"]}, (
            "crawl_config came back as a raw string or not at all — the crawl loop "
            "cannot read seed_urls off it"
        )
        assert text_row.crawl_config is None

    asyncio.run(_run())


@pytest.mark.infra
def test_record_job_progress_is_lease_guarded(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """A crawl reports page-by-page progress while it runs, and it must
    not be able to do so after losing its lease — the same guard
    `heartbeat_job` uses (`id`, `lease_owner`, `status = 'running'`).

    Three cases, because only the first is the happy one: the holding
    owner writes and gets `True`; a DIFFERENT owner gets `False` and
    changes nothing (the case that matters — a worker whose lease expired
    and was re-claimed elsewhere must not overwrite the new owner's
    progress with its own stale view); and a job that is not `running`
    gets `False` too."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        queue = f"q-{uuid.uuid4().hex[:10]}"
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            job_id = uuid.uuid4()
            await connection.execute(
                "INSERT INTO ingestion_jobs "
                "(id, source_id, source_version_id, status, kind, attempt, max_attempts, queue, "
                " requested_by, lease_owner) "
                "VALUES ($1, $2, NULL, 'queued', 'source_sync', 1, 3, $3, $4, NULL)",
                job_id,
                source_id,
                queue,
                infra_workspace["user_id"],
            )
        finally:
            await connection.close()

        progress = {"pages_done": 3, "pages_total": 10}
        async with infra_repository(infra_settings) as repo:
            # Not running yet: refused.
            assert await repo.record_job_progress(job_id, progress=progress, lease_owner="worker-a") is False

            connection = await asyncpg.connect(infra_settings.database_url)
            try:
                await connection.execute(
                    "UPDATE ingestion_jobs SET status = 'running', lease_owner = 'worker-a', "
                    "lease_expires_at = now() + interval '5 minutes' WHERE id = $1",
                    job_id,
                )
            finally:
                await connection.close()

            assert await repo.record_job_progress(job_id, progress=progress, lease_owner="worker-a") is True
            # The lease moved on; the old owner must not be able to write.
            assert (
                await repo.record_job_progress(
                    job_id, progress={"pages_done": 99}, lease_owner="worker-b"
                )
                is False
            )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            stored = await connection.fetchval("SELECT progress FROM ingestion_jobs WHERE id = $1", job_id)
            if isinstance(stored, str):
                stored = json.loads(stored)
            assert stored == progress, "a non-holding owner overwrote the lease holder's progress"
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_stage_page_chunks_and_copy_by_reference_do_not_collide_concurrently(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """The real shape of a crawl: some pages changed (staged fresh, with
    new embeddings) and some did not (copied by reference), all into ONE
    snapshot, all concurrently.

    Both writers assign ordinals from the target snapshot's current
    maximum, so both must take the SAME snapshot-keyed advisory lock. If
    only the copy path takes it, a stage racing a copy silently drops rows
    through `ON CONFLICT DO NOTHING` — silently, which is why this asserts
    the exact row COUNT and the contiguity of the ordinals rather than
    merely that nothing raised.

    `stage_chunks` (the train path) is deliberately NOT in this race: a
    train job stages one source version's chunks and never mixes with page
    copies, so it keeps its existing lock-free write."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            old_snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            new_snapshot = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=2
            )
            await _set_active(connection, source_id, old_snapshot)
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            # Two unchanged pages, already chunked in the active snapshot.
            reused: list[uuid.UUID] = []
            ordinal = 0
            for index in range(2):
                page = await repo.upsert_page(
                    workspace_id, agent_id, source_id,
                    canonical_url=f"https://example.invalid/kept-{index}", now=now,
                )
                version = await repo.insert_page_version(
                    page.id, fetched_at=now, http_status=200,
                    content_sha256=hashlib.sha256(f"kept {index}".encode("utf-8")).hexdigest(),
                    content=f"kept {index}", byte_size=6,
                )
                await repo.add_snapshot_member(old_snapshot, version.id, ordinal=index)
                await repo.add_snapshot_member(new_snapshot, version.id, ordinal=index)
                reused.append(version.id)
                connection = await asyncpg.connect(infra_settings.database_url)
                try:
                    for _ in range(2):
                        await _insert_chunk(
                            connection, workspace_id=workspace_id, agent_id=agent_id,
                            source_id=source_id, source_version_id=old_snapshot, ordinal=ordinal,
                            text=f"kept {index} chunk {ordinal}", embedding=_vector(0.5),
                            page_version_id=version.id,
                        )
                        ordinal += 1
                finally:
                    await connection.close()

            # Two changed pages, staged fresh into the new snapshot.
            changed: list[uuid.UUID] = []
            for index in range(2):
                page = await repo.upsert_page(
                    workspace_id, agent_id, source_id,
                    canonical_url=f"https://example.invalid/changed-{index}", now=now,
                )
                version = await repo.insert_page_version(
                    page.id, fetched_at=now, http_status=200,
                    content_sha256=hashlib.sha256(f"changed {index}".encode("utf-8")).hexdigest(),
                    content=f"changed {index}", byte_size=9,
                )
                await repo.add_snapshot_member(new_snapshot, version.id, ordinal=2 + index)
                changed.append(version.id)

            staged_chunks: list[tuple[str, list[float]]] = [
                ("fresh chunk a", _vector(0.25)),
                ("fresh chunk b", _vector(0.75)),
            ]
            counts = await asyncio.gather(
                repo.copy_chunks_by_reference(new_snapshot, reused[0]),
                repo.stage_page_chunks(
                    new_snapshot, changed[0], staged_chunks,
                    workspace_id=workspace_id, agent_id=agent_id, source_id=source_id,
                ),
                repo.copy_chunks_by_reference(new_snapshot, reused[1]),
                repo.stage_page_chunks(
                    new_snapshot, changed[1], staged_chunks,
                    workspace_id=workspace_id, agent_id=agent_id, source_id=source_id,
                ),
            )
            assert list(counts) == [2, 2, 2, 2]

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await connection.fetch(
                "SELECT ordinal, page_version_id FROM knowledge_chunks "
                "WHERE source_version_id = $1 ORDER BY ordinal",
                new_snapshot,
            )
            ordinals = [r["ordinal"] for r in rows]
            assert len(ordinals) == 8, f"rows were dropped by ON CONFLICT DO NOTHING: {ordinals}"
            assert ordinals == list(range(8)), f"ordinals are not contiguous from 0: {ordinals}"
            assert {r["page_version_id"] for r in rows} == set(reused) | set(changed)
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_tombstone_pages_absent_from_clears_on_return_and_is_idempotent(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """A page that 404s in one sync and comes back in the next must lose
    its tombstone — otherwise the flag records "gone" forever for a page
    the site plainly still has, and the count TASK-0016 renders drifts up
    and never down.

    Also: calling twice for the same snapshot returns 0 the second time.
    The return value is "how many were NEWLY tombstoned", not "how many
    are tombstoned", so a retried sync must not double-count."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(connection, workspace_id=workspace_id, agent_id=agent_id)
            snapshot_a = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            snapshot_b = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=2
            )
        finally:
            await connection.close()

        now = datetime.now(timezone.utc)
        async with infra_repository(infra_settings) as repo:
            page = await repo.upsert_page(
                workspace_id, agent_id, source_id,
                canonical_url="https://example.invalid/flaky", now=now,
            )
            version = await repo.insert_page_version(
                page.id, fetched_at=now, http_status=200,
                content_sha256=hashlib.sha256(b"flaky").hexdigest(), content="flaky", byte_size=5,
            )
            # Snapshot A does not contain it: the page went missing.
            assert await repo.tombstone_pages_absent_from(source_id, snapshot_a, now=now) == 1
            # Idempotent: it is already tombstoned, so nothing is NEWLY so.
            assert await repo.tombstone_pages_absent_from(source_id, snapshot_a, now=now) == 0

            state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
            assert state is not None and state.tombstoned_count == 1

            # Snapshot B found it again.
            await repo.add_snapshot_member(snapshot_b, version.id, ordinal=0)
            assert await repo.tombstone_pages_absent_from(source_id, snapshot_b, now=now) == 0

            state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
            assert state is not None and state.tombstoned_count == 0, (
                "a page that came back kept its tombstone — the flag only ever counts up"
            )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            tombstone = await connection.fetchval(
                "SELECT tombstoned_at FROM knowledge_pages WHERE id = $1", page.id
            )
            assert tombstone is None
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Structural: the fake keeps pace with the Protocol (offline)
# ---------------------------------------------------------------------------


def test_fake_repository_satisfies_every_new_protocol_method() -> None:
    """Every method TASK-0015 adds must exist on the Protocol, on the
    asyncpg implementation AND on the offline fake, with the same
    parameter names — a Protocol method missing from the fake breaks the
    whole offline API suite, and one missing from the asyncpg class
    typechecks and then fails at runtime in `.3`.

    Checked against `NEW_PROTOCOL_METHODS`, a hand-written list. Deriving
    the set from the Protocol instead would make this pass vacuously
    while every one of the three surfaces was still empty (EXP-0006: a
    structural test must fail on ABSENCE, not only on mismatch)."""

    missing_protocol = [n for n in NEW_PROTOCOL_METHODS if not hasattr(WorkspaceAgentRepository, n)]
    assert not missing_protocol, f"missing from WorkspaceAgentRepository Protocol: {missing_protocol}"

    missing_impl = [n for n in NEW_PROTOCOL_METHODS if not hasattr(AsyncpgWorkspaceAgentRepository, n)]
    assert not missing_impl, f"missing from AsyncpgWorkspaceAgentRepository: {missing_impl}"

    missing_fake = [n for n in NEW_PROTOCOL_METHODS if not hasattr(FakeKnowledgeRepository, n)]
    assert not missing_fake, f"missing from FakeKnowledgeRepository: {missing_fake}"

    for name in NEW_PROTOCOL_METHODS:
        protocol_params = list(inspect.signature(getattr(WorkspaceAgentRepository, name)).parameters)
        for other, label in (
            (AsyncpgWorkspaceAgentRepository, "asyncpg implementation"),
            (FakeKnowledgeRepository, "fake"),
        ):
            params = list(inspect.signature(getattr(other, name)).parameters)
            assert params == protocol_params, (
                f"{name}: the {label}'s parameter names differ from the Protocol's "
                f"(protocol={protocol_params}, {label}={params})"
            )
