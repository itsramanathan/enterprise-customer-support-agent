"""TASK-0010 group (c) (`docs/specs/phase2-contracts.md` §11.4, ADR 0038):
`enterprise_support_agent.knowledge.sync_due` and `.sync_scheduler` — the
enqueue-only CLI/scheduler pair that turns "what's due" into a queued
`ingestion_jobs` row without ever importing, let alone running, stage
code.

Offline (static + pure-function): neither module imports
`ingestion_pipeline`, `ingestion_runner`, or any `embedding_*`/
`chunking_*` module (AST over import statements — the same "no stage
code" claim §11.4 makes for `enqueue_due_source_syncs` itself, now
checked at the CLI/scheduler layer too); `sync_scheduler.seconds_until_next`
covers the four shapes a daily due-at check needs (later today, already
passed, exact-second coincidence, midnight wrap).

Infra (`@pytest.mark.infra`, real compose Postgres): `sync_due.enqueue_due`
against fixture sources (due / not due / disabled source / schedule
disabled / already has an open job) enqueues exactly the due one, with
`requested_by=SYSTEM_USER_ID` and the configured queue; `main()` prints
the documented line; a real subprocess run of `python3 -m
enterprise_support_agent.knowledge.sync_due` is also shown once, against
a per-test queue so the live compose `worker` (which claims from the
default queue) can never consume this test's fixture rows.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.api.seed import SYSTEM_USER_ID
from enterprise_support_agent.knowledge import sync_due
from enterprise_support_agent.knowledge.sync_scheduler import seconds_until_next

from .conftest import infra_repository

REPO_ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN_MODULE_PREFIXES = ("ingestion_pipeline", "ingestion_runner", "embedding_", "chunking_")


def _imported_module_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[-1])
            for alias in node.names:
                names.add(alias.name)
    return names


@pytest.mark.parametrize(
    "module_path",
    [
        "src/enterprise_support_agent/knowledge/sync_due.py",
        "src/enterprise_support_agent/knowledge/sync_scheduler.py",
    ],
)
def test_module_imports_no_stage_code(module_path: str) -> None:
    imported = _imported_module_names(REPO_ROOT / module_path)
    for name in imported:
        assert not name.startswith(FORBIDDEN_MODULE_PREFIXES), (
            f"{module_path} imports {name!r} — sync_due/sync_scheduler must never import stage code"
        )


# --- seconds_until_next --------------------------------------------------


def test_seconds_until_next_later_today() -> None:
    now = datetime(2026, 8, 28, 1, 0, 0, tzinfo=timezone.utc)
    assert seconds_until_next(now, "02:00") == 3600.0


def test_seconds_until_next_already_passed_rolls_to_tomorrow() -> None:
    now = datetime(2026, 8, 28, 3, 0, 0, tzinfo=timezone.utc)
    expected = (datetime(2026, 8, 29, 2, 0, 0, tzinfo=timezone.utc) - now).total_seconds()
    assert seconds_until_next(now, "02:00") == expected


def test_seconds_until_next_exactly_now_rolls_to_tomorrow() -> None:
    now = datetime(2026, 8, 28, 2, 0, 0, tzinfo=timezone.utc)
    assert seconds_until_next(now, "02:00") == 24 * 3600.0


def test_seconds_until_next_midnight_wrap() -> None:
    now = datetime(2026, 8, 28, 23, 30, 0, tzinfo=timezone.utc)
    assert seconds_until_next(now, "00:15") == 45 * 60.0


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
                "UPDATE knowledge_sources SET schedule_enabled = true, next_sync_at = $1 WHERE id = $2",
                now - timedelta(hours=1), due.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, next_sync_at = $1 WHERE id = $2",
                now + timedelta(hours=1), not_due.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, next_sync_at = $1, disabled_at = now() "
                "WHERE id = $2",
                now - timedelta(hours=1), disabled.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = false, next_sync_at = $1 WHERE id = $2",
                now - timedelta(hours=1), schedule_off.id,
            )
            await conn.execute(
                "UPDATE knowledge_sources SET schedule_enabled = true, next_sync_at = $1 WHERE id = $2",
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


@pytest.mark.infra
def test_main_prints_the_enqueued_count(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    queue = f"q-sync-due-main-{uuid.uuid4().hex[:10]}"
    database_url = infra_settings.database_url
    assert database_url is not None  # filled by Settings' own _fill_database_url validator
    monkeypatch.setenv("KNOWLEDGE_JOB_QUEUE", queue)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SESSION_SECRET", "a" * 32)

    exit_code = sync_due.main([])
    assert exit_code == 0
    captured = capsys.readouterr()
    assert "enqueued 0 source_sync job(s)" in captured.out


@pytest.mark.infra
def test_real_module_invocation_enqueues_and_prints(infra_settings: Settings) -> None:
    queue = f"q-sync-due-subprocess-{uuid.uuid4().hex[:10]}"
    database_url = infra_settings.database_url
    assert database_url is not None  # filled by Settings' own _fill_database_url validator
    env = {
        "DATABASE_URL": database_url,
        "SESSION_SECRET": "a" * 32,
        "KNOWLEDGE_JOB_QUEUE": queue,
        "PATH": os.environ.get("PATH", ""),
    }
    result = subprocess.run(
        [sys.executable, "-m", "enterprise_support_agent.knowledge.sync_due"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "enqueued" in result.stdout and "source_sync job(s)" in result.stdout
