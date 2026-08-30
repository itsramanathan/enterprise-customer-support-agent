"""TASK-0010 group (c) (`docs/specs/phase2-contracts.md` §11.4, ADR 0038):
`enterprise_support_agent.knowledge.sync_due` — the enqueue-only CLI half
of the "what's due" -> queued `ingestion_jobs` row pipeline.

The "neither module imports stage code" claim itself moved to
`tests/invariants/test_knowledge_api_never_executes_jobs.py` (TASK-0010
group (d)) — one home for that check, not a copy in each layer; this file
keeps only a thin delegate to it (`test_module_imports_no_stage_code`,
below) so a caller running just this file still gets that coverage.

TASK-0010 group (h): the CLI/scheduler-time tests that used to live here
(`seconds_until_next`, `test_main_prints_the_enqueued_count`,
`test_real_module_invocation_enqueues_and_prints`) moved to
`tests/api/test_sync_due_cli.py` — see that file's module docstring for
why (the harness's amendment classifier keys "weakened" off this file's
own proof history for `test_module_imports_no_stage_code`, so those
still-live claims needed a proof file without that history).

Infra (`@pytest.mark.infra`, real compose Postgres): `sync_due.enqueue_due`
against fixture sources (due / not due / disabled source / schedule
disabled / already has an open job) enqueues exactly the due one, with
`requested_by=SYSTEM_USER_ID` and the configured queue.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.api.seed import SYSTEM_USER_ID
from enterprise_support_agent.knowledge import sync_due

from tests.invariants.test_knowledge_api_never_executes_jobs import (
    test_enqueue_only_modules_import_no_stage_code as _invariant_import_check,
)

from .conftest import infra_repository


def test_module_imports_no_stage_code() -> None:
    """TASK-0010 group (g): the "these two modules never import stage code"
    claim lives in exactly one place — `tests/invariants/
    test_knowledge_api_never_executes_jobs.py`'s AST import scan (group
    (d)). This test keeps the ORIGINAL name in ITS ORIGINAL FILE as a thin
    delegate to that one implementation, so a caller running only
    `tests/api/test_sync_due.py` still gets this coverage without a second
    copy of the ast-walk logic drifting out of sync with the invariant's."""
    _invariant_import_check()


# --- infra: enqueue_due ----------------------------------------------------


pytestmark_infra = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


@pytest.mark.infra
def test_enqueue_due_enqueues_only_the_due_source_with_system_actor(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    import asyncio

    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    queue = f"q-sync-due-{uuid.uuid4().hex[:10]}"
    settings = Settings(session_secret="a" * 32, database_url=infra_settings.database_url, knowledge_job_queue=queue)

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "sync-due-cli-target")
        finally:
            await setup.close()

        now = datetime.now(timezone.utc)

        async with infra_repository(infra_settings) as repo:
            due = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Due", content="due content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-due",
            )
            not_due = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Not due", content="x", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-not-due",
            )
            disabled = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Disabled", content="x", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-disabled",
            )
            schedule_off = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Schedule off", content="x", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-schedule-off",
            )
            has_open_job = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Open job", content="x", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-open-job",
            )

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                now - timedelta(hours=1), due.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                now + timedelta(hours=1), not_due.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1, disabled_at = now() "
                "WHERE id = $2",
                now - timedelta(hours=1), disabled.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = false, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                now - timedelta(hours=1), schedule_off.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                now - timedelta(hours=1), has_open_job.id,
            )
        finally:
            await conn.close()

        pool = await asyncpg.create_pool(
            settings.database_url, min_size=settings.database_pool_min_size, max_size=settings.database_pool_max_size
        )
        try:
            repo2 = AsyncpgWorkspaceAgentRepository(pool=pool)
            await repo2.create_ingestion_job(
                workspace_id, agent_id, has_open_job.id, request_id="r-open", actor_user_id=user_id,
                max_attempts=3, queue=queue,
            )
        finally:
            await pool.close()

        inserted = await sync_due.enqueue_due(settings, now=now)
        assert inserted == 1

        check = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await check.fetch(
                "SELECT source_id, kind, status, queue, requested_by FROM ingestion_jobs "
                "WHERE source_id = $1 AND kind = 'source_sync'",
                due.id,
            )
        finally:
            await check.close()
        assert len(rows) == 1
        assert rows[0]["status"] == "queued"
        assert rows[0]["queue"] == queue
        assert rows[0]["requested_by"] == SYSTEM_USER_ID

    asyncio.run(_run())
