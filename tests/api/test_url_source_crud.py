"""TASK-0016.2 — URL source create/read/edit (`docs/specs/
phase2-contracts.md` §16.1/§16.2).

Offline against `FakeKnowledgeRepository`, except
`test_a_url_source_is_created_with_its_crawl_config_in_one_insert`, which
is `@pytest.mark.infra`: the single-statement write exists because of
migration 0011's CHECK `ck_knowledge_sources_crawl_config_pairs_with_url`,
and a fake cannot refuse a constraint violation, so a fake-only proof of
that claim would pass straight through to production. It follows
`tests/api/test_knowledge_migration_infra.py`'s conventions — one
throwaway workspace/user/agent, plain `def test_...` with `asyncio.run(...)`
inside, loud skip when compose Postgres is unreachable.

The two counts in `sync_state` are TASK-0015's and are NOT retested here:
`test_page_count_and_tombstoned_count_come_from_active_snapshot_membership`
asserts only that this serializer passes 0015's numbers through unchanged
and does not recompute either of them.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import datetime, timezone

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import (
    AgentRow,
    AsyncpgWorkspaceAgentRepository,
    MembershipRow,
)
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

SETTINGS = Settings(session_secret="a" * 32)
_NOW = datetime(2026, 8, 30, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000201")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000202")
EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000002e1")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(
        agents=[DEMO_AGENT],
        memberships=[
            MembershipRow(
                workspace_id=WORKSPACE_ID, workspace_name="Demo",
                user_id=EDITOR_USER_ID, role="editor",
            )
        ],
    )
    app = create_app(SETTINGS)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _editor(app: FastAPI) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=EDITOR_USER_ID, email=f"{EDITOR_USER_ID}@acme.com",
        settings=SETTINGS, now=lambda: _NOW,
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _config(**overrides: object) -> dict[str, object]:
    config: dict[str, object] = {
        "seed_urls": ["https://example.com/docs"],
        "sitemap_urls": [],
        "allowed_domains": ["example.com"],
        "path_rules": {"allow": [], "deny": []},
        "max_pages": 50,
        "max_depth": 2,
        "allowed_ports": [],
        "schedule_enabled": True,
        "schedule_hours": 168,
    }
    config.update(overrides)
    return config


def test_create_url_source_persists_the_canonical_crawl_config() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    # Every one of these differs from its canonical form: uppercase scheme
    # and host, the scheme's default port spelled out, a dot segment, and a
    # tracking parameter TASK-0014's canonicaliser strips.
    response = client.post(
        f"{_BASE}/sources",
        json={
            "source_type": "url",
            "title": "Docs",
            "crawl_config": _config(
                seed_urls=["HTTPS://Example.COM:443/docs/./guide?utm_source=news"],
                sitemap_urls=["HTTPS://Example.COM/sitemap.xml"],
                allowed_domains=["example.com"],
            ),
        },
    )
    assert response.status_code == 201, response.text

    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    # What is stored is what TASK-0014's canonicaliser produced, not the
    # raw string the caller typed — so a later `?q=` substring search and a
    # later crawl agree about what this source points at.
    assert stored["seed_urls"] == ["https://example.com/docs/guide"]
    assert stored["sitemap_urls"] == ["https://example.com/sitemap.xml"]

    body_config = response.json()["source"]["url"]["crawl_config"]
    assert body_config["seed_urls"] == ["https://example.com/docs/guide"]


def test_create_url_source_without_a_crawl_config_is_refused() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    response = client.post(
        f"{_BASE}/sources", json={"source_type": "url", "title": "Docs"}
    )
    # A typed 422 — the constraint is the backstop, the route owes the
    # operator the readable refusal. A raw constraint violation surfacing
    # as a 500 fails this test just as an accepted 2xx does.
    assert response.status_code == 422, response.text
    assert repository._sources == {}

    # And the pairing holds in the other direction.
    non_url = client.post(
        f"{_BASE}/sources",
        json={"source_type": "text", "title": "Doc", "content": "hi",
              "crawl_config": _config()},
    )
    assert non_url.status_code == 422, non_url.text


def test_put_crawl_config_creates_no_version_and_leaves_the_active_version_live() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID,
        contents=["snapshot one", "snapshot two"], source_type="url",
        title="Docs", active_index=0, crawl_config=_config(),
    )
    before = client.get(f"{_BASE}/sources/{source_id}")
    assert before.status_code == 200, before.text
    active_before = before.json()["source"]["active_version"]
    versions_before = len(before.json()["versions"])
    assert active_before is not None

    response = client.put(
        f"{_BASE}/sources/{source_id}",
        json={"crawl_config": _config(max_pages=7, schedule_hours=24)},
    )
    assert response.status_code == 200, response.text

    after = client.get(f"{_BASE}/sources/{source_id}")
    assert after.status_code == 200, after.text
    # The obvious implementation reuses the version-bump path and takes the
    # agent's current answers offline to change a setting that only affects
    # the NEXT sync. Both halves are asserted: no new version row, and the
    # SAME active version still being served.
    assert len(after.json()["versions"]) == versions_before
    assert after.json()["source"]["active_version"] == active_before
    assert after.json()["source"]["url"]["crawl_config"]["max_pages"] == 7


def test_put_crawl_config_records_the_crawl_config_update_audit_event() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["snapshot"],
        source_type="url", title="Docs", active_index=0, crawl_config=_config(),
    )
    repository.audit_events.clear()

    response = client.put(
        f"{_BASE}/sources/{source_id}", json={"crawl_config": _config(max_depth=1)}
    )
    assert response.status_code == 200, response.text

    actions = [event["action"] for event in repository.audit_events]
    # Under this verb and no other: a change to what a crawler will fetch
    # must be attributable.
    assert actions == ["knowledge_source.crawl_config_update"], repository.audit_events
    assert repository.audit_events[0]["resource_id"] == source_id


def test_get_source_returns_url_block_with_crawl_config_and_sync_state() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["snapshot"],
        source_type="url", title="Docs", active_index=0, crawl_config=_config(),
    )

    # A twin read would be a second authority for one fact and could drift
    # from the one the sync engine writes, so the proof is that 0015's
    # EXISTING method is the one that answered.
    calls: list[uuid.UUID] = []
    original = repository.get_source_sync_state

    async def _recording(workspace_id, agent_id, sid):  # type: ignore[no-untyped-def]
        calls.append(sid)
        return await original(workspace_id, agent_id, sid)

    repository.get_source_sync_state = _recording  # type: ignore[method-assign]

    response = client.get(f"{_BASE}/sources/{source_id}")
    assert response.status_code == 200, response.text

    url_block = response.json()["source"]["url"]
    assert url_block is not None
    assert url_block["crawl_config"]["seed_urls"] == ["https://example.com/docs"]
    assert set(url_block["sync_state"].keys()) == {
        "last_synced_at", "next_sync_at", "last_sync_error", "page_count", "tombstoned_count"
    }
    assert calls == [source_id]


def test_non_url_source_carries_a_null_url_block() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    for source_type in ("text", "qa", "file"):
        source_id = repository._seed_source(
            workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["body"],
            source_type=source_type, title=f"{source_type} source",
        )
        response = client.get(f"{_BASE}/sources/{source_id}")
        assert response.status_code == 200, response.text
        # `null`, not an absent key and never an empty/default-filled
        # crawl_config, which would suggest crawl settings that can never
        # take effect.
        assert "url" in response.json()["source"]
        assert response.json()["source"]["url"] is None

    listed = client.get(f"{_BASE}/sources")
    assert listed.status_code == 200
    assert all(source["url"] is None for source in listed.json()["sources"])


def test_page_count_and_tombstoned_count_come_from_active_snapshot_membership() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["snapshot"],
        source_type="url", title="Docs", active_index=0, crawl_config=_config(),
    )
    state = repository._sources[source_id]
    active_version_id = state.active_version_id
    assert active_version_id is not None

    async def _seed_pages() -> None:
        # Two pages in the ACTIVE snapshot's membership...
        for path in ("/a", "/b"):
            page = await repository.upsert_page(
                WORKSPACE_ID, AGENT_ID, source_id,
                canonical_url=f"https://example.com{path}", now=_NOW,
            )
            version = await repository.insert_page_version(
                page.id, fetched_at=_NOW, http_status=200,
                content_sha256="sha", content="body", byte_size=4,
            )
            await repository.add_snapshot_member(active_version_id, version.id, ordinal=1)
        # ...and three page identities carrying a tombstone, one of which is
        # one of the two above. The two numbers are over DIFFERENT tables and
        # neither may be inferred from the other (§15.4).
        await repository.upsert_page(
            WORKSPACE_ID, AGENT_ID, source_id, canonical_url="https://example.com/gone", now=_NOW
        )
        for page in list(repository._pages.values()):
            if page.source_id == source_id and page.canonical_url != "https://example.com/b":
                repository._pages[page.id] = type(page)(
                    id=page.id, workspace_id=page.workspace_id, agent_id=page.agent_id,
                    source_id=page.source_id, canonical_url=page.canonical_url,
                    first_seen_at=page.first_seen_at, tombstoned_at=_NOW,
                )

    asyncio.run(_seed_pages())

    expected = asyncio.run(repository.get_source_sync_state(WORKSPACE_ID, AGENT_ID, source_id))
    assert expected is not None
    assert (expected.page_count, expected.tombstoned_count) == (2, 2)

    response = client.get(f"{_BASE}/sources/{source_id}")
    assert response.status_code == 200, response.text
    sync_state = response.json()["source"]["url"]["sync_state"]
    # Passed through unchanged. In particular tombstoned_count is NOT
    # "corrected" to be membership-derived, which would make it 1 here.
    assert sync_state["page_count"] == expected.page_count
    assert sync_state["tombstoned_count"] == expected.tombstoned_count


# --- infra: the single-statement write path (§16.1) ------------------------


class _RecordingConnection:
    """Records every SQL string this connection is asked to run, then
    delegates. Enough surface for `create_source`'s transaction; anything
    else raises `AttributeError` loudly rather than silently passing."""

    def __init__(self, connection: asyncpg.Connection, log: list[str]) -> None:
        self._connection = connection
        self._log = log

    async def execute(self, query: str, *args: object) -> object:
        self._log.append(query)
        return await self._connection.execute(query, *args)

    async def fetchrow(self, query: str, *args: object) -> object:
        self._log.append(query)
        return await self._connection.fetchrow(query, *args)

    async def fetchval(self, query: str, *args: object) -> object:
        self._log.append(query)
        return await self._connection.fetchval(query, *args)

    async def fetch(self, query: str, *args: object) -> object:
        self._log.append(query)
        return await self._connection.fetch(query, *args)

    def transaction(self) -> object:
        return self._connection.transaction()


class _RecordingPool:
    def __init__(self, pool: asyncpg.Pool, log: list[str]) -> None:
        self._pool = pool
        self._log = log

    async def acquire(self) -> _RecordingConnection:
        return _RecordingConnection(await self._pool.acquire(), self._log)

    async def release(self, connection: _RecordingConnection) -> None:
        await self._pool.release(connection._connection)


@pytest.mark.infra
def test_a_url_source_is_created_with_its_crawl_config_in_one_insert(
    infra_settings: Settings, infra_workspace: dict[str, uuid.UUID]
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    log: list[str] = []
    seen: dict[str, object] = {}

    async def _run() -> None:
        pool = await asyncpg.create_pool(infra_settings.database_url, min_size=1, max_size=2)
        try:
            agent_id = uuid.uuid4()
            connection = await pool.acquire()
            try:
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                    agent_id, workspace_id, f"infra-test-agent-{agent_id}",
                )
            finally:
                await pool.release(connection)

            repository = AsyncpgWorkspaceAgentRepository(pool=_RecordingPool(pool, log))  # type: ignore[arg-type]
            source = await repository.create_source(
                workspace_id, agent_id,
                source_type="url", title="Docs site", content="", qa=None,
                crawl_config={
                    "seed_urls": ["https://example.com/docs"],
                    "sitemap_urls": [], "allowed_domains": ["example.com"],
                    "path_rules": {"allow": [], "deny": []},
                    "max_pages": 25, "max_depth": 2, "allowed_ports": [],
                    "schedule_enabled": True, "schedule_hours": 24,
                },
                actor_user_id=user_id, reason=None, request_id="infra-test",
            )
            seen["source_id"] = source.id
            seen["crawl_config"] = source.crawl_config
        finally:
            await pool.close()

    asyncio.run(_run())

    inserts = [q for q in log if "INSERT INTO knowledge_sources" in q]
    updates = [q for q in log if "UPDATE knowledge_sources" in q]

    # The end state alone would also be satisfied by a two-step write inside
    # one transaction, which the pairing CHECK refuses at the first
    # statement — so the SINGLE statement is what is asserted.
    assert len(inserts) == 1, log
    assert "crawl_config" in inserts[0], inserts[0]
    assert updates == [], updates
    assert seen["crawl_config"] is not None


# --- §15.8 page failures on the wire (orchestrator request, 2026-08-30) ----


def _job_with_progress(repository: FakeKnowledgeRepository, source_id, progress: dict) -> uuid.UUID:
    """Give the source's job row a `progress` payload, the way the crawl
    worker's `record_job_progress` does mid-run."""
    async def _make() -> uuid.UUID:
        job = await repository.create_ingestion_job(
            WORKSPACE_ID, AGENT_ID, source_id,
            request_id="r", actor_user_id=EDITOR_USER_ID, max_attempts=3, queue="default",
        )
        repository._replace_job(job.id, replace(job, progress=progress))
        return job.id

    return asyncio.run(_make())


def test_job_progress_page_failures_reach_the_wire() -> None:
    """§15.8's per-page failures are written to `ingestion_jobs.progress`
    by the crawl worker, but `_serialize_job` never emitted them — so the
    data existed in the database and no client could read it, and the
    per-page failure UI had no source. Not a §16.8-frozen id: the frozen
    list is a floor, not a ceiling.

    The list is rendered VERBATIM. `error_kind` is a member of §15.8's
    closed CRAWL_FAILURE_KINDS vocabulary, authored in the backend, and
    is never a raw exception string and never a resolved IP address — a
    failure record leaking the address a hostname resolved to would hand
    back exactly the network information §14.2 exists to withhold. So
    this route reshapes nothing.
    """
    app, repository = _app_and_repo()
    client = _editor(app)

    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["snapshot"],
        source_type="url", title="Docs", active_index=0, crawl_config=_config(),
    )
    failures = [
        {"canonical_url": "https://example.com/a", "error_kind": "page_fetch_failed", "http_status": 503},
        {"canonical_url": "https://example.com/b", "error_kind": "page_too_large", "http_status": None},
    ]
    job_id = _job_with_progress(repository, source_id, {"page_failures": failures})

    response = client.get(f"{_BASE}/jobs/{job_id}")
    assert response.status_code == 200, response.text
    assert response.json()["job"]["progress"] == {"page_failures": failures}


def test_a_job_with_no_page_failures_carries_no_progress_key() -> None:
    """Absence, not an empty object — the same discipline the retrieval
    preview's `page` key already follows (§16.2). A text/qa/file train job
    has no page failures to report, and an empty `progress` on it would
    invite a UI to render "0 pages failed" for a source that was never
    crawled."""
    app, repository = _app_and_repo()
    client = _editor(app)

    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["body"],
        source_type="text", title="Doc", active_index=0,
    )
    job_id = _job_with_progress(repository, source_id, {})

    response = client.get(f"{_BASE}/jobs/{job_id}")
    assert response.status_code == 200, response.text
    assert "progress" not in response.json()["job"], response.json()["job"]
