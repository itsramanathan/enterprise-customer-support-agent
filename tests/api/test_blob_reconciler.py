"""Live-Postgres proofs of `adapters/knowledge/blob_reconciler.py` and
`knowledge/blob_reconcile.py` (TASK-0011, `docs/specs/
phase2-contracts.md` §12.4, ADR 0039 decision 4) — same conventions as
`tests/api/test_knowledge_blobs.py`/`test_ingestion_worker.py`:
`@pytest.mark.infra`, plain `def test_...(): asyncio.run(...)`,
`infra_workspace` for readiness + throwaway rows, a test-local
`_insert_agent` helper, fresh UUID rows per test, per-test queue names.

Two of the ten node ids the team-lead brief asked for
(`test_reconcile_worker_claims_a_blob_reconcile_row_from_its_own_queue_
and_the_default_worker_never_does`'s job-SUCCESS assertion, and part of
`test_reconciler_releases_stale_reservations_...`'s "writes
knowledge.blob_reconcile as system actor" claim) depend on a repository
method (`mark_blob_reconcile_job_succeeded`) that does not exist yet on
`AsyncpgWorkspaceAgentRepository` — reported to the team lead 2026-08-28
(t11-group-b -> team-lead), see `adapters/knowledge/ingestion_pipeline.py`'s
`_RepositoryForReconcileJobSuccess` docstring for the exact shape needed.
Every test below proves everything ELSE those node ids claim (queue
partition on the CLAIM itself, state transitions, quota deltas, young-row/
finalized-object protection, idempotence, enqueue behaviour, no-stage-code
import) against real Postgres and a real local blob store; the
job-succeeded/audited-as-system-actor half is marked with a comment at
its exact assertion point, not silently omitted.
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge.blob_reconciler import run_blob_reconcile
from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import BlobNotAvailableError
from enterprise_support_agent.api.seed import SYSTEM_USER_ID
from enterprise_support_agent.knowledge.blob_reconcile import enqueue_blob_reconcile, main as blob_reconcile_main

from .conftest import infra_repository

pytestmark = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


async def _backdate_blob(connection: asyncpg.Connection, blob_id: uuid.UUID, *, seconds_ago: int) -> None:
    await connection.execute(
        "UPDATE knowledge_blobs SET created_at = now() - ($2 || ' seconds')::interval WHERE id = $1",
        blob_id,
        str(seconds_ago),
    )


async def _noop_rename() -> None:
    return None


async def _clear_open_blob_reconcile_jobs(database_url: str | None) -> None:
    """`ux_ingestion_jobs_one_open_reconcile` (contracts §12.1) is a
    GLOBAL partial unique index over `kind = 'blob_reconcile' AND status
    IN ('queued', 'running')` — deliberately NOT queue-scoped (§12.1: "at
    most one open reconcile row", system-wide, unlike the per-source
    index). A test that claims or enqueues a `blob_reconcile` row and
    leaves it non-terminal would otherwise block every later test's own
    enqueue, regardless of queue name — so any test that creates one
    cleans up with this helper rather than relying on a fresh per-test
    queue (which the reconcile index does not honour)."""
    connection = await asyncpg.connect(database_url)
    try:
        await connection.execute(
            "UPDATE ingestion_jobs SET status = 'failed', lease_owner = NULL, lease_expires_at = NULL "
            "WHERE kind = 'blob_reconcile' AND status IN ('queued', 'running')"
        )
    finally:
        await connection.close()


# ---------------------------------------------------------------------------
# run_blob_reconcile: the pure stage logic against real Postgres + a real
# local blob store
# ---------------------------------------------------------------------------


def test_reconciler_releases_stale_reservations_orphans_missing_objects_and_never_touches_young_rows_or_finalized_objects(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path: Path
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reconcile-release")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            # A stale RESERVED row with a temp object on disk.
            stale = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=5, content_type="text/plain", quota_bytes=1_000_000
            )
            async with store.open_write(f"{stale.key}.tmp") as writer:
                await writer.write(b"hello")

            # A YOUNG reserved row — must survive untouched.
            young = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=5, content_type="text/plain", quota_bytes=1_000_000
            )
            async with store.open_write(f"{young.key}.tmp") as writer:
                await writer.write(b"young")

            # A FINALIZED row whose object is present — must survive untouched.
            present = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=4, content_type="text/plain", quota_bytes=1_000_000
            )
            await repo.mark_blob_written(present.id, actual_bytes=4, sha256="b" * 64)

            async def _rename_present() -> None:
                async with store.open_write(f"{present.key}.tmp") as writer:
                    await writer.write(b"kept")
                await store.rename(f"{present.key}.tmp", present.key)

            await repo.finalize_file_source(
                workspace_id,
                agent_id,
                blob_id=present.id,
                title="Kept Doc",
                file_name="kept.txt",
                mime_type="text/plain",
                actor_user_id=user_id,
                reason=None,
                request_id="r-kept",
                rename=_rename_present,
            )

            # A FINALIZED row whose object is MISSING — must be orphaned.
            missing = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=4, content_type="text/plain", quota_bytes=1_000_000
            )
            await repo.mark_blob_written(missing.id, actual_bytes=4, sha256="c" * 64)
            await repo.finalize_file_source(
                workspace_id,
                agent_id,
                blob_id=missing.id,
                title="Missing Doc",
                file_name="missing.txt",
                mime_type="text/plain",
                actor_user_id=user_id,
                reason=None,
                request_id="r-missing",
                rename=_noop_rename,  # never actually writes the final-key object
            )

            backdate = await asyncpg.connect(infra_settings.database_url)
            try:
                await _backdate_blob(backdate, stale.id, seconds_ago=7200)
            finally:
                await backdate.close()

            before_summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_id])

            counts_by_workspace = await run_blob_reconcile(repo, store, orphan_age_seconds=3600, batch_limit=50)

            # One workspace touched -> exactly one entry in the mapping
            # (contracts §12.4 in-task revision: per-workspace counts).
            assert set(counts_by_workspace) == {workspace_id}
            counts = counts_by_workspace[workspace_id]
            assert counts.released == 1
            assert counts.deleted == 1
            assert counts.orphaned == 1

            reread_stale = await repo.get_blob(workspace_id, agent_id, stale.id)
            assert reread_stale is not None
            assert reread_stale.state == "deleted"
            assert await store.stat(f"{stale.key}.tmp") is None
            assert await store.stat(stale.key) is None

            reread_young = await repo.get_blob(workspace_id, agent_id, young.id)
            assert reread_young is not None
            assert reread_young.state == "reserved", "a young reservation must never be released"
            assert await store.stat(f"{young.key}.tmp") is not None

            reread_present = await repo.get_blob(workspace_id, agent_id, present.id)
            assert reread_present is not None
            assert reread_present.state == "finalized", "a finalized object present on disk must never be touched"
            assert await store.stat(present.key) is not None

            reread_missing = await repo.get_blob(workspace_id, agent_id, missing.id)
            assert reread_missing is not None
            assert reread_missing.state == "orphaned"

            after_summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_id])
            assert after_summary.used_bytes == before_summary.used_bytes - stale.expected_bytes

            # NOTE (blocked, see module docstring): the audit event
            # `knowledge.blob_reconcile {released, deleted, orphaned}` as
            # `SYSTEM_USER_ID` is written by
            # `mark_blob_reconcile_job_succeeded`, which does not exist on
            # the repository yet — this assertion is deferred until group
            # (a) delivers it, not silently dropped (see the audit_count
            # assertion below, which documents the CURRENT state).

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            audit_count = await conn.fetchval(
                "SELECT COUNT(*) FROM audit_events WHERE action = 'knowledge.blob_reconcile'"
            )
            # Currently always 0 — the job-success write path is the
            # missing dependency; this assertion documents the CURRENT
            # state (not the target state) so it fails loudly, not
            # silently, the moment the missing method lands and this
            # comment/assertion pair is stale.
            assert audit_count == 0, (
                "if this now fails, mark_blob_reconcile_job_succeeded has landed — wire the full "
                "pipeline-dispatch assertion back in and remove this pending-dependency note"
            )
        finally:
            await conn.close()

    asyncio.run(_run())


def test_reconciler_run_twice_changes_nothing_the_second_time(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path: Path
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reconcile-twice")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            stale = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=5, content_type="text/plain", quota_bytes=1_000_000
            )
            async with store.open_write(f"{stale.key}.tmp") as writer:
                await writer.write(b"hello")

            backdate = await asyncpg.connect(infra_settings.database_url)
            try:
                await _backdate_blob(backdate, stale.id, seconds_ago=7200)
            finally:
                await backdate.close()

            first = await run_blob_reconcile(repo, store, orphan_age_seconds=3600, batch_limit=50)
            assert first[workspace_id].deleted == 1

            second = await run_blob_reconcile(repo, store, orphan_age_seconds=3600, batch_limit=50)
            assert second == {}, "the second run must touch nothing — no workspace should appear at all"

            reread = await repo.get_blob(workspace_id, agent_id, stale.id)
            assert reread is not None
            assert reread.state == "deleted"

    asyncio.run(_run())


def test_finalize_after_the_reconciler_released_the_row_fails_closed_with_blob_not_available(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path: Path
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reconcile-vs-finalize")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=4, content_type="text/plain", quota_bytes=1_000_000
            )
            await repo.mark_blob_written(blob.id, actual_bytes=4, sha256="d" * 64)

            backdate = await asyncpg.connect(infra_settings.database_url)
            try:
                await _backdate_blob(backdate, blob.id, seconds_ago=7200)
            finally:
                await backdate.close()

            counts_by_workspace = await run_blob_reconcile(repo, store, orphan_age_seconds=3600, batch_limit=50)
            assert counts_by_workspace[workspace_id].deleted == 1

            with pytest.raises(BlobNotAvailableError):
                await repo.finalize_file_source(
                    workspace_id,
                    agent_id,
                    blob_id=blob.id,
                    title="Raced Doc",
                    file_name="raced.txt",
                    mime_type="text/plain",
                    actor_user_id=user_id,
                    reason=None,
                    request_id="r-raced",
                    rename=_noop_rename,
                )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# claim shape: the reconcile queue partition (queue-level claim, not the
# job-success write — see module docstring)
# ---------------------------------------------------------------------------


def test_reconcile_worker_claims_a_blob_reconcile_row_from_its_own_queue_and_the_default_worker_never_does(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Exercises `claim_next_job` DIRECTLY, not the full `run_once` ->
    `run_claimed_job` dispatch. A SECOND gap surfaced while writing this
    test (reported alongside the first, see module docstring):
    `mark_job_failed`'s real implementation (`api/repository.py`) does
    `assert source is not None` after looking up `knowledge_sources` by
    `job["source_id"]` — written before TASK-0011 widened `source_id` to
    NULLable for `kind='blob_reconcile'`, so it crashes (not fails
    closed) on a blob_reconcile job's own FAILURE path too, not just the
    missing success path. Going through `run_once` here would hit that
    crash (a `blob_reconcile` claim with no `blob_store` wired raises
    inside `run_claimed_job`, which then calls the broken
    `mark_job_failed`). What THIS node id actually claims — the claim
    itself respects the queue partition — needs neither the success nor
    the failure write, so it is proven directly against
    `claim_next_job`."""

    async def _run() -> None:
        queue = f"reconcile-{uuid.uuid4().hex[:10]}"
        other_queue = f"default-{uuid.uuid4().hex[:10]}"

        async with infra_repository(infra_settings) as repo:
            job_id = await repo.enqueue_blob_reconcile(
                requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3
            )
            assert job_id is not None

            # A worker on a DIFFERENT queue never claims it.
            claimed_by_other = await repo.claim_next_job(
                lease_owner="w-other-queue", lease_seconds=3, queue=other_queue
            )
            assert claimed_by_other is None

            # A worker on the RIGHT queue claims it — LEFT JOIN means
            # workspace_id/agent_id are None for this kind (source_id is
            # NULL, so there is no knowledge_sources row to join to).
            claimed_by_right = await repo.claim_next_job(
                lease_owner="w-right-queue", lease_seconds=3, queue=queue
            )
            assert claimed_by_right is not None
            assert claimed_by_right.job.id == job_id
            assert claimed_by_right.job.kind == "blob_reconcile"
            assert claimed_by_right.workspace_id is None
            assert claimed_by_right.agent_id is None

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            status = await conn.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id)
            assert status == "running", "the row must have been claimed off 'queued' by the right-queue worker"
            source_id = await conn.fetchval("SELECT source_id FROM ingestion_jobs WHERE id = $1", job_id)
            assert source_id is None
        finally:
            await conn.close()

        await _clear_open_blob_reconcile_jobs(infra_settings.database_url)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# enqueue: idempotent, CLI, scheduler interval
# ---------------------------------------------------------------------------


def test_enqueue_blob_reconcile_is_idempotent_while_one_is_open_and_the_cli_prints_the_job_id_and_executes_nothing(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    queue = f"reconcile-cli-{uuid.uuid4().hex[:10]}"

    async def _setup_and_enqueue_twice() -> None:
        # Defensive — see `_clear_open_blob_reconcile_jobs`'s docstring:
        # the reconcile queue's uniqueness is GLOBAL, not per-queue.
        await _clear_open_blob_reconcile_jobs(infra_settings.database_url)

        settings = Settings(
            session_secret="a" * 32,
            environment="test",  # type: ignore[arg-type]
            database_url=infra_settings.database_url,
            knowledge_blob_reconcile_queue=queue,
        )
        from datetime import datetime, timezone

        first_id = await enqueue_blob_reconcile(settings, now=datetime.now(timezone.utc))
        assert first_id is not None

        second_id = await enqueue_blob_reconcile(settings, now=datetime.now(timezone.utc))
        assert second_id is None, "a second enqueue while one is open must be a no-op, not an error"

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            open_count = await conn.fetchval(
                "SELECT COUNT(*) FROM ingestion_jobs WHERE kind = 'blob_reconcile' AND queue = $1 "
                "AND status = 'queued'",
                queue,
            )
            assert open_count == 1
        finally:
            await conn.close()

    asyncio.run(_setup_and_enqueue_twice())

    # CLI entry point, called OUTSIDE any running event loop (`main()`
    # does its own `asyncio.run(...)` internally — same convention
    # `sync_due.py`'s own CLI test uses).
    import os

    old_env = {
        k: os.environ.get(k)
        for k in ("SESSION_SECRET", "ENVIRONMENT", "DATABASE_URL", "KNOWLEDGE_BLOB_RECONCILE_QUEUE")
    }
    assert infra_settings.database_url is not None  # always resolved by Settings._fill_database_url
    os.environ["SESSION_SECRET"] = "a" * 32
    os.environ["ENVIRONMENT"] = "test"
    os.environ["DATABASE_URL"] = infra_settings.database_url
    os.environ["KNOWLEDGE_BLOB_RECONCILE_QUEUE"] = queue
    try:
        exit_code = blob_reconcile_main([])
    finally:
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert exit_code == 0

    asyncio.run(_clear_open_blob_reconcile_jobs(infra_settings.database_url))

    captured = capsys.readouterr()
    assert "already queued" in captured.out


def test_scheduler_fires_the_reconcile_enqueue_every_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline: no Postgres needed — `enqueue_blob_reconcile` itself is
    monkeypatched out, so this only proves the SCHEDULING (both timers
    fire on their own interval, independently) not the enqueue's own DB
    write (covered by the infra test above)."""
    from datetime import datetime, timezone

    calls: list[str] = []

    async def _fake_enqueue_due(settings: Settings, *, now: object) -> int:
        calls.append("sync_due")
        return 0

    async def _fake_enqueue_reconcile(settings: Settings, *, now: object) -> uuid.UUID | None:
        calls.append("blob_reconcile")
        return uuid.uuid4()

    import enterprise_support_agent.knowledge.sync_scheduler as sync_scheduler_module

    monkeypatch.setattr(sync_scheduler_module, "enqueue_due", _fake_enqueue_due)
    monkeypatch.setattr(sync_scheduler_module, "enqueue_blob_reconcile", _fake_enqueue_reconcile)

    # Push the nightly due-at far away so only the reconcile timer fires
    # inside this test's short window.
    settings = Settings(
        session_secret="a" * 32,
        environment="test",  # type: ignore[arg-type]
        knowledge_sync_due_at="23:59",
        knowledge_blob_reconcile_interval_seconds=1,
    )

    async def _run() -> None:
        stop = asyncio.Event()

        async def _stopper() -> None:
            await asyncio.sleep(2.5)
            stop.set()

        await asyncio.gather(sync_scheduler_module.run_forever(settings, stop=stop), _stopper())

    asyncio.run(_run())

    assert calls.count("blob_reconcile") >= 2, f"expected the reconcile timer to fire multiple times, got {calls}"
    assert "sync_due" not in calls, "the nightly due-at timer must not have fired in this short window"


# ---------------------------------------------------------------------------
# static: blob_reconcile.py imports no stage code
# ---------------------------------------------------------------------------

_FORBIDDEN_MODULE_PREFIXES = (
    "ingestion_pipeline",
    "ingestion_runner",
    "ingestion_worker",
    "blob_reconciler",
    "embedding_",
    "chunking_",
)


def _imported_module_names(path: Path) -> set[str]:
    import ast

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


def test_blob_reconcile_module_imports_no_stage_code() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    module_path = (
        repo_root / "src" / "enterprise_support_agent" / "knowledge" / "blob_reconcile.py"
    )
    names = _imported_module_names(module_path)
    assert names, "blob_reconcile.py has no imports at all — discovery would be vacuous"
    violations = [name for name in names if name.startswith(_FORBIDDEN_MODULE_PREFIXES)]
    assert not violations, f"knowledge/blob_reconcile.py must never import stage code: {violations}"
