"""TASK-0015.4 — the SCHEDULED half of sync semantics (`docs/specs/
phase2-contracts.md` §15.7 and §15.9): which sources the nightly sweep
picks up, and what a failure does to when the next one happens.

Four claims. Three are database facts about statements
`repository.enqueue_due_source_syncs` / `record_sync_outcome` issue, and
run against the real compose Postgres through `infra_repository` — the
predicate `source_type = 'url'` lives in SQL, so a fake asserting it would
be asserting its own reimplementation. The fourth is offline.

`test_due_set_excludes_file_sources` is the proof §15.7 explicitly owes
("**Files are never re-synced.** This is a MUST, and `source_type = 'url'`
is the mechanism"). Its non-vacuity was checked by falsification: delete
that one predicate from `enqueue_due_source_syncs`' SQL and this test —
and only this test — goes red, because every other due-set assertion in
the repo uses url sources throughout.

Conventions as `test_knowledge_pages_repository.py`: `infra_repository` as
an async context manager entered inside the caller's own `asyncio.run(...)`
(pools are loop-bound), one throwaway workspace per test via
`infra_workspace`, plain `def test_...`.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge import errors
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.api.seed import SYSTEM_USER_ID

from .conftest import infra_repository

# 0011's `ck_knowledge_sources_crawl_config_pairs_with_url`: a url source
# always carries a crawl config and a non-url source never does.
CRAWL_CONFIG = '{"seed_urls": ["https://example.invalid/"]}'

QUEUE = "task-0015-4-due-set"


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
        agent_id,
        workspace_id,
        f"due-set-agent-{agent_id}",
    )
    return agent_id


async def _insert_source(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_type: str = "url",
    schedule_enabled: bool = True,
    next_sync_at: datetime | None = None,
    disabled: bool = False,
) -> uuid.UUID:
    source_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO knowledge_sources "
        "(id, workspace_id, agent_id, source_type, title, schedule_enabled, next_sync_at, "
        " disabled_at, crawl_config) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb)",
        source_id,
        workspace_id,
        agent_id,
        source_type,
        f"{source_type} source",
        schedule_enabled,
        next_sync_at,
        datetime.now(timezone.utc) if disabled else None,
        CRAWL_CONFIG if source_type == "url" else None,
    )
    return source_id


async def _queued_source_ids(connection: asyncpg.Connection, candidates: list[uuid.UUID]) -> set[uuid.UUID]:
    """Which of `candidates` now have a `source_sync` row. Asked per
    source id rather than by counting the sweep's return value: the sweep
    is global (it has no workspace parameter), so any other test's rows
    would make a count assertion meaningless here."""
    rows = await connection.fetch(
        "SELECT DISTINCT source_id FROM ingestion_jobs "
        "WHERE kind = 'source_sync' AND source_id = ANY($1::uuid[])",
        candidates,
    )
    return {row["source_id"] for row in rows}


@pytest.mark.infra
def test_due_set_excludes_file_sources(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§15.7's MUST. Two sources, identical in every respect the sweep
    looks at — both `schedule_enabled`, both with `next_sync_at` an hour
    in the past, neither disabled — differing only in `source_type`. The
    url one is enqueued; the file one is not.

    A file source with a past `next_sync_at` is not a hypothetical: 0008
    gave every source those columns, so any file source that ever had one
    set is a row the sweep would have picked up and handed to a crawler
    that cannot crawl it. `rescan` (§13.5) remains the only scheduled file
    job."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            url_source = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id,
                source_type="url", next_sync_at=past,
            )
            file_source = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id,
                source_type="file", next_sync_at=past,
            )
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            await repo.enqueue_due_source_syncs(
                now=datetime.now(timezone.utc), max_attempts=3, queue=QUEUE, requested_by=SYSTEM_USER_ID
            )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            enqueued = await _queued_source_ids(connection, [url_source, file_source])
        finally:
            await connection.close()

        assert url_source in enqueued, "an enabled, due url source must be swept up"
        assert file_source not in enqueued, (
            "a file source was enqueued for a crawl — §15.7's source_type = 'url' predicate is "
            "the mechanism that makes 'files are never re-synced' true, and it is missing"
        )

    asyncio.run(_run())


@pytest.mark.infra
def test_due_set_excludes_schedule_disabled_and_disabled_sources(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """The other two predicates, and the future-dated case that makes
    backoff work at all.

    Four url sources, all past-due except where noted: one eligible, one
    with `schedule_enabled = false`, one soft-deleted (`disabled_at` set),
    and one whose `next_sync_at` is in the FUTURE — the state
    `record_sync_outcome` leaves a source in after a failure. The last is
    what makes §15.9's backoff more than a stored number: if the sweep
    ignored `next_sync_at`, a failing source would be retried every tick
    no matter what the backoff wrote."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        now = datetime.now(timezone.utc)
        past, future = now - timedelta(hours=1), now + timedelta(hours=4)
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            eligible = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id, next_sync_at=past
            )
            schedule_off = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id,
                schedule_enabled=False, next_sync_at=past,
            )
            soft_deleted = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id,
                next_sync_at=past, disabled=True,
            )
            backing_off = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id, next_sync_at=future
            )
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            await repo.enqueue_due_source_syncs(
                now=now, max_attempts=3, queue=QUEUE, requested_by=SYSTEM_USER_ID
            )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            enqueued = await _queued_source_ids(
                connection, [eligible, schedule_off, soft_deleted, backing_off]
            )
        finally:
            await connection.close()

        assert enqueued == {eligible}, (
            f"expected only the eligible source to be swept up, got {enqueued} "
            f"(eligible={eligible}, schedule_off={schedule_off}, soft_deleted={soft_deleted}, "
            f"backing_off={backing_off})"
        )

    asyncio.run(_run())


@pytest.mark.infra
def test_success_resets_the_failure_counter_and_clears_last_sync_error(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§15.9's success arm, asserted through the sweep rather than only
    through the stored columns.

    `test_knowledge_pages_repository.py` already pins the arithmetic
    `record_sync_outcome` writes. What is NOT covered there, and is the
    reason this test exists at this seam, is that the reset actually puts
    the source back in the due set: a success is supposed to end the
    backoff, and it only does so if `next_sync_at = now + schedule_hours`
    is a time the sweep will later accept. So: fail twice (next attempt
    +4 h, out of the due set), succeed with `schedule_hours` back-dated so
    the resulting `next_sync_at` is in the past, and watch the source
    become due again."""

    async def _run() -> None:
        workspace_id = infra_workspace["workspace_id"]
        now = datetime.now(timezone.utc)
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id = await _insert_source(
                connection, workspace_id=workspace_id, agent_id=agent_id,
                next_sync_at=now - timedelta(hours=1),
            )
        finally:
            await connection.close()

        async with infra_repository(infra_settings) as repo:
            for _ in range(2):
                await repo.record_sync_outcome(
                    source_id, now=now, ok=False,
                    error=errors.IngestionFailureKind.FETCH_TIMEOUT, schedule_hours=24,
                )
            state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
            assert state is not None
            assert state.consecutive_sync_failures == 2
            assert state.last_sync_error == errors.IngestionFailureKind.FETCH_TIMEOUT
            assert state.next_sync_at == now + timedelta(hours=4)

            # A success ends the backoff. `schedule_hours` is passed as the
            # configured value, and `now` is back-dated by the same amount
            # so the resulting next_sync_at lands in the past — the sweep
            # is what is under test here, not the clock.
            await repo.record_sync_outcome(
                source_id, now=now - timedelta(hours=25), ok=True, error=None, schedule_hours=24
            )
            state = await repo.get_source_sync_state(workspace_id, agent_id, source_id)
            assert state is not None
            assert state.consecutive_sync_failures == 0
            assert state.last_sync_error is None

            await repo.enqueue_due_source_syncs(
                now=now, max_attempts=3, queue=QUEUE, requested_by=SYSTEM_USER_ID
            )

        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            enqueued = await _queued_source_ids(connection, [source_id])
        finally:
            await connection.close()

        assert enqueued == {source_id}, (
            "a succeeded sync must return the source to the due set — a reset that leaves "
            "next_sync_at where the backoff put it is a source that silently stops syncing"
        )

    asyncio.run(_run())


def test_last_sync_error_is_a_translated_code_not_an_exception_string() -> None:
    """§15.8: `last_sync_error` stores a code from the CLOSED vocabulary
    `adapters/knowledge/errors.py` defines, never `str(exc)`.

    Membership in that vocabulary is the assertion, not length — length is
    not falsifiable, and a truncated exception string is short too. The
    second half of the test proves the first half discriminates: the raw
    exception text this classification came from is NOT a member, so a
    round trip that stored it would fail here.

    Offline, and it needs no database: `classify`/`translate` are pure,
    and the persistence half of the same claim is
    `test_success_resets_the_failure_counter_and_clears_last_sync_error`
    above. The STATIC half — that no `mark_job_failed`/`record_sync_
    outcome` call site anywhere under `src/` passes a raw exception — is
    already owned repo-wide by `tests/invariants/
    test_job_errors_are_translated.py`; it is not restated here."""
    vocabulary = set(errors.USER_MESSAGES)
    assert vocabulary, "the failure-kind vocabulary must be non-empty for this assertion to mean anything"

    exc = TimeoutError("connection to 10.4.2.11:5432 timed out after 30s")
    kind = errors.classify(exc)

    assert kind in vocabulary, f"{kind!r} is not a member of the closed failure vocabulary"
    assert str(exc) not in vocabulary, (
        "the raw exception text is a member of the vocabulary — this assertion cannot "
        "distinguish a translated code from a leaked exception string"
    )
    assert kind != str(exc)

    # And the value is not merely non-raw: it carries no address, port or
    # stack detail out of the exception it came from. §15.8's prohibition
    # is about exactly this leak (§14.2 exists to withhold it).
    assert "10.4.2.11" not in kind and "5432" not in kind


def test_asyncpg_repository_is_the_single_write_path_for_sync_state() -> None:
    """Non-vacuity guard for the three infra tests above: they would all
    pass against a repository that had quietly lost `record_sync_outcome`
    or `enqueue_due_source_syncs` if those tests were the only check, so
    the two method names are pinned here explicitly (EXP-0006 — a
    structural test must fail on ABSENCE, not just on misbehaviour)."""
    for name in ("record_sync_outcome", "enqueue_due_source_syncs", "get_source_sync_state"):
        assert callable(getattr(AsyncpgWorkspaceAgentRepository, name, None)), (
            f"AsyncpgWorkspaceAgentRepository.{name} is missing"
        )
