"""Live-Postgres proofs of `adapters/knowledge/blob_reconciler.py` and
`knowledge/blob_reconcile.py` (TASK-0011, `docs/specs/
phase2-contracts.md` §12.4, ADR 0039 decision 4) — same conventions as
`tests/api/test_knowledge_blobs.py`/`test_ingestion_worker.py`:
`@pytest.mark.infra`, plain `def test_...(): asyncio.run(...)`,
`infra_workspace` for readiness + throwaway rows, a test-local
`_insert_agent` helper, fresh UUID rows per test, per-test queue names.

HISTORICAL NOTE: an earlier version of this suite reported (2026-08-28,
t11-group-b -> team-lead) that two node ids depended on a repository
method (originally guessed as `mark_blob_reconcile_job_succeeded`) that
did not exist yet, and that `mark_job_failed` crashed on a `blob_reconcile`
row's `source_id IS NULL`. The team lead resolved both same-session:
`WorkspaceAgentRepository.mark_job_succeeded` (lease-guarded, one
`audit_events` row per touched workspace via `AuditEventSpec`) now exists,
and `mark_job_failed` now skips the `knowledge_sources` lookup/audit for a
NULL-source row instead of asserting. Every claim this suite makes is now
proven directly — `test_mark_job_succeeded_is_lease_guarded_and_writes_
one_audit_row_per_workspace`, `test_reconcile_worker_run_once_claims_and_
succeeds_a_real_blob_reconcile_job`, and `test_a_failing_blob_reconcile_
job_is_marked_failed_with_a_translated_error_and_does_not_crash` cover the
three gaps end to end.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import timedelta
from pathlib import Path

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge.blob_reconciler import run_blob_reconcile
from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import BlobNotAvailableError
from enterprise_support_agent.api.seed import SYSTEM_USER_ID
from enterprise_support_agent.knowledge.blob_reconcile import enqueue_blob_reconcile, main as blob_reconcile_main
from enterprise_support_agent.domain.knowledge import AuditEventSpec
from enterprise_support_agent.knowledge.ingestion_worker import WorkerDeps, run_once

from .conftest import infra_repository

pytestmark = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


async def _noop_rename() -> None:
    return None


async def _clear_open_blob_reconcile_jobs(database_url: str | None, *, queue: str) -> None:
    """TASK-0011 (g) fix: `ux_ingestion_jobs_one_open_reconcile` (contracts
    §12.1, in-task revision 2026-08-29, `migrations/versions/
    0009_knowledge_files_and_blobs.py`) is now scoped `(kind, queue)`, NOT
    `kind` alone — every queue gets its OWN "at most one open reconcile
    row" slot, precisely so a per-test queue (§11.1) can never collide
    with the live compose scheduler's queue, or with another test's
    queue. This helper used to clear EVERY open `blob_reconcile` row
    system-wide under the (now stale) assumption that the index was
    global; doing that today would be destructive to whatever else
    legitimately owns an open row on some OTHER queue (the live
    scheduler's own in-flight enqueue, for instance) — a real consumer's
    row this caller has no business touching. It now clears only rows on
    THIS caller's own `queue`, which is the only defensive cleanup a
    per-test queue could ever actually need."""
    connection = await asyncpg.connect(database_url)
    try:
        await connection.execute(
            "UPDATE ingestion_jobs SET status = 'failed', lease_owner = NULL, lease_expires_at = NULL "
            "WHERE kind = 'blob_reconcile' AND queue = $1 AND status IN ('queued', 'running')",
            queue,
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

            # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): no backdating
            # -- every row above has its REAL `created_at` (whenever
            # `reserve_blob` actually ran, seconds ago at most), which a
            # live compose reconciler worker (real wall-clock `now`,
            # sharing this dev database) would never treat as stale
            # inside a 3600s window. Only THIS call's own synthetic `now`
            # discriminates stale-from-young, and it is derived from the
            # rows' own REAL timestamps rather than an arbitrary offset:
            # `young` is created strictly after `stale` above (real time
            # order), so `now = young.created_at + orphan_age_seconds`
            # puts `stale` (older than `young` by construction) just past
            # the threshold and `young` exactly AT it -- `created_at <
            # now - interval` is false for a row exactly at the boundary,
            # so `young` survives by the same "<" the reconciler's own
            # query uses, not a hand-picked gap.
            before_summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_id])

            orphan_age_seconds = 3600
            # TASK-0011 (g) fix (EXP-0012 class): scoped to THIS test's own workspace —
            # unscoped, this run would also sweep every other workspace's finalized rows
            # in the shared dev database (including the seeded demo workspace's genuine
            # ones) and mark them orphaned, since this test's own `tmp_path`-backed store
            # has no way to see their real objects on disk.
            counts_by_workspace = await run_blob_reconcile(
                repo,
                store,
                orphan_age_seconds=orphan_age_seconds,
                batch_limit=50,
                now=young.created_at + timedelta(seconds=orphan_age_seconds),
                workspace_id=workspace_id,
            )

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

            # The audit event `knowledge.blob_reconcile {released, deleted,
            # orphaned}` as SYSTEM_USER_ID is written by
            # `mark_job_succeeded`, not `run_blob_reconcile` itself (that
            # separation is the same one `run_claimed_job` keeps between
            # "run the stage" and "record the outcome") — exercised here
            # directly, the same shape `ingestion_pipeline.py`'s dispatch
            # uses, to prove the claim end to end without going through the
            # full worker loop (that's `test_reconcile_worker_run_once_
            # claims_and_succeeds_a_real_blob_reconcile_job` below).
            queue = f"reconcile-audit-{uuid.uuid4().hex[:10]}"
            # TASK-0011 (g) fix (EXP-0012 class): scoped to THIS test's own workspace,
            # matching the direct run_blob_reconcile(workspace_id=workspace_id) call
            # above — this job is never actually dispatched (mark_job_succeeded is
            # exercised directly, not via run_once), so the scope is inert here, but
            # it keeps this call site honest about which workspace it stands in for.
            job_id = await repo.enqueue_blob_reconcile(
                requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3, workspace_id=workspace_id
            )
            assert job_id is not None
            claimed = await repo.claim_next_job(lease_owner="w-audit-proof", lease_seconds=60, queue=queue)
            assert claimed is not None and claimed.job.id == job_id

            succeeded = await repo.mark_job_succeeded(
                job_id,
                lease_owner="w-audit-proof",
                actor_user_id=SYSTEM_USER_ID,
                request_id="r-audit-proof",
                audit_events=[
                    AuditEventSpec(workspace_id=ws, action="knowledge.blob_reconcile", after=c.as_dict())
                    for ws, c in counts_by_workspace.items()
                ],
            )
            assert succeeded is True

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await conn.fetch(
                "SELECT workspace_id, actor_user_id, action, after FROM audit_events WHERE resource_id = $1",
                job_id,
            )
            assert len(rows) == 1, "one workspace touched -> exactly one audit row"
            row = rows[0]
            assert row["workspace_id"] == workspace_id
            assert row["actor_user_id"] == SYSTEM_USER_ID
            assert row["action"] == "knowledge.blob_reconcile"
            after = json.loads(row["after"])
            assert after == {"released": 1, "deleted": 1, "orphaned": 1}
        finally:
            await conn.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# TASK-0011 (g) fix (EXP-0012 class): a reconcile run is scopable by
# workspace. Root cause this closes: `run_blob_reconcile` swept EVERY
# workspace's finalized rows, so `test_reconciler_releases_stale_
# reservations_...` above (which uses its own `tmp_path`-backed
# `LocalBlobStore`, with no view of any OTHER workspace's REAL objects on
# disk) failed `risk verify` — it saw the seeded demo workspace's genuine
# finalized rows as "object missing" and marked them `orphaned`,
# destructively and cross-tenant, purely as a side effect of sharing a
# dev database with other tests/e2e runs. `workspace_id` is now a
# REQUIRED (no default) keyword on `run_blob_reconcile` and both
# `RepositoryForReconciler` list methods — `None` means "every
# workspace" (the pipeline dispatch's own case, §12.4: "a reconcile spans
# workspaces"), a concrete id scopes both stages to just that workspace.
# ---------------------------------------------------------------------------


def test_reconciler_run_scoped_to_one_workspace_never_touches_another_workspaces_rows(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path: Path
) -> None:
    workspace_a = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_a = await _insert_agent(setup, workspace_a, "reconcile-scope-a")
            workspace_b = await _insert_workspace(setup, f"reconcile-scope-b-{uuid.uuid4()}")
            agent_b = await _insert_agent(setup, workspace_b, "reconcile-scope-b")
        finally:
            await setup.close()

        try:
            async with infra_repository(infra_settings) as repo:
                # Workspace A: a stale reserved row with a temp object this test's OWN store
                # wrote — the in-scope candidate a reconcile run scoped to A must transition.
                stale_a = await repo.reserve_blob(
                    workspace_a, agent_a, expected_bytes=5, content_type="text/plain", quota_bytes=1_000_000
                )
                async with store.open_write(f"{stale_a.key}.tmp") as writer:
                    await writer.write(b"hello")

                # Workspace B: a FINALIZED row whose final-key object was never written to
                # THIS test's store (same shape as the real defect: this test's `tmp_path`
                # store has no way to see another workspace's real objects) — from an
                # unscoped reconcile's point of view this looks exactly like "object
                # missing", so it is the sharpest possible proof that scoping actually
                # excludes it, not just that this test happens not to look for it.
                finalized_b = await repo.reserve_blob(
                    workspace_b, agent_b, expected_bytes=4, content_type="text/plain", quota_bytes=1_000_000
                )
                await repo.mark_blob_written(finalized_b.id, actual_bytes=4, sha256="e" * 64)
                await repo.finalize_file_source(
                    workspace_b,
                    agent_b,
                    blob_id=finalized_b.id,
                    title="Other Workspace Doc",
                    file_name="other.txt",
                    mime_type="text/plain",
                    actor_user_id=user_id,
                    reason=None,
                    request_id="r-scope-b",
                    rename=_noop_rename,  # never actually writes the final-key object
                )

                # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): no backdating -- see the
                # sibling tests above for why.
                counts_by_workspace = await run_blob_reconcile(
                    repo,
                    store,
                    orphan_age_seconds=3600,
                    batch_limit=50,
                    now=stale_a.created_at + timedelta(seconds=3601),
                    workspace_id=workspace_a,
                )

                assert set(counts_by_workspace) == {
                    workspace_a
                }, "a reconcile run scoped to workspace A must never surface workspace B in its counts"
                assert counts_by_workspace[workspace_a].deleted == 1

                reread_stale_a = await repo.get_blob(workspace_a, agent_a, stale_a.id)
                assert reread_stale_a is not None
                assert reread_stale_a.state == "deleted"

                reread_finalized_b = await repo.get_blob(workspace_b, agent_b, finalized_b.id)
                assert reread_finalized_b is not None
                assert reread_finalized_b.state == "finalized", (
                    "workspace B's row (missing object, but out of scope) must never be "
                    "orphaned by a reconcile run scoped to workspace A"
                )
        finally:
            teardown = await asyncpg.connect(infra_settings.database_url)
            try:
                await teardown.execute("DELETE FROM workspaces WHERE id = $1", workspace_b)
            finally:
                await teardown.close()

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

            # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): no backdating
            # -- `stale.created_at` is real; only this call's synthetic
            # `now` (well past its own real creation moment) makes it
            # stale, so a live reconciler using real wall-clock time never
            # sees this fresh row as a candidate.
            reconcile_now = stale.created_at + timedelta(seconds=3601)
            # TASK-0011 (g) fix (EXP-0012 class): scoped to THIS test's own workspace —
            # see the sibling test above for why an unscoped run is unsafe against a
            # shared dev database.
            first = await run_blob_reconcile(
                repo, store, orphan_age_seconds=3600, batch_limit=50, now=reconcile_now, workspace_id=workspace_id
            )
            assert first[workspace_id].deleted == 1

            second = await run_blob_reconcile(
                repo, store, orphan_age_seconds=3600, batch_limit=50, now=reconcile_now, workspace_id=workspace_id
            )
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

            # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): no backdating
            # -- see the sibling tests above for why.
            # TASK-0011 (g) fix (EXP-0012 class): scoped to THIS test's own workspace —
            # see the sibling tests above for why an unscoped run is unsafe against a
            # shared dev database.
            counts_by_workspace = await run_blob_reconcile(
                repo,
                store,
                orphan_age_seconds=3600,
                batch_limit=50,
                now=blob.created_at + timedelta(seconds=3601),
                workspace_id=workspace_id,
            )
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
# mark_job_succeeded: lease-guarded, one audit row per touched workspace
# ---------------------------------------------------------------------------


async def _insert_workspace(connection: asyncpg.Connection, name: str) -> uuid.UUID:
    workspace_id = uuid.uuid4()
    await connection.execute("INSERT INTO workspaces (id, name) VALUES ($1, $2)", workspace_id, name)
    return workspace_id


def test_mark_job_succeeded_is_lease_guarded_and_writes_one_audit_row_per_workspace(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_a = infra_workspace["workspace_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            workspace_b = await _insert_workspace(setup, f"reconcile-mark-succeeded-b-{uuid.uuid4()}")
        finally:
            await setup.close()

        try:
            queue = f"reconcile-mark-{uuid.uuid4().hex[:10]}"
            async with infra_repository(infra_settings) as repo:
                # --- lost-lease case: wrong lease_owner writes nothing ---
                # TASK-0011 (g) fix (EXP-0012 class): workspace_id=None — this job is
                # never actually dispatched (mark_job_succeeded is exercised directly
                # below, with hand-built AuditEventSpec rows spanning BOTH workspace_a
                # and workspace_b), so no single workspace scope would be honest here.
                job_id = await repo.enqueue_blob_reconcile(
                    requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3, workspace_id=None
                )
                assert job_id is not None
                claimed = await repo.claim_next_job(lease_owner="owner-a", lease_seconds=60, queue=queue)
                assert claimed is not None and claimed.job.id == job_id

                lost = await repo.mark_job_succeeded(
                    job_id,
                    lease_owner="owner-b",  # wrong owner — lease not held
                    actor_user_id=SYSTEM_USER_ID,
                    request_id="r-lost-lease",
                    audit_events=[AuditEventSpec(workspace_id=workspace_a, action="knowledge.blob_reconcile", after={"released": 1})],
                )
                assert lost is False

                conn = await asyncpg.connect(infra_settings.database_url)
                try:
                    status = await conn.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id)
                    assert status == "running", "a lost-lease call must write nothing — status stays running"
                    audit_count = await conn.fetchval(
                        "SELECT COUNT(*) FROM audit_events WHERE resource_id = $1", job_id
                    )
                    assert audit_count == 0
                finally:
                    await conn.close()

                # --- real success, two workspaces touched ---
                succeeded = await repo.mark_job_succeeded(
                    job_id,
                    lease_owner="owner-a",
                    actor_user_id=SYSTEM_USER_ID,
                    request_id="r-two-workspaces",
                    audit_events=[
                        AuditEventSpec(
                            workspace_id=workspace_a,
                            action="knowledge.blob_reconcile",
                            after={"released": 1, "deleted": 1, "orphaned": 0},
                        ),
                        AuditEventSpec(
                            workspace_id=workspace_b,
                            action="knowledge.blob_reconcile",
                            after={"released": 0, "deleted": 0, "orphaned": 2},
                        ),
                    ],
                )
                assert succeeded is True

                conn = await asyncpg.connect(infra_settings.database_url)
                try:
                    status = await conn.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id)
                    assert status == "succeeded"
                    rows = await conn.fetch(
                        "SELECT workspace_id, actor_user_id, action, after, resource_type, resource_id, "
                        "request_id FROM audit_events WHERE resource_id = $1 ORDER BY workspace_id",
                        job_id,
                    )
                    assert len(rows) == 2, "exactly one audit row per touched workspace"
                    seen_workspaces = {row["workspace_id"] for row in rows}
                    assert seen_workspaces == {workspace_a, workspace_b}
                    for row in rows:
                        assert row["actor_user_id"] == SYSTEM_USER_ID
                        assert row["action"] == "knowledge.blob_reconcile"
                        assert row["resource_type"] == "ingestion_job"
                        assert row["resource_id"] == job_id
                        assert row["request_id"] == "r-two-workspaces"
                finally:
                    await conn.close()

                # --- empty audit_events: still succeeds, writes zero rows ---
                job_id_2 = await repo.enqueue_blob_reconcile(
                    requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3, workspace_id=None
                )
                assert job_id_2 is not None
                claimed_2 = await repo.claim_next_job(lease_owner="owner-c", lease_seconds=60, queue=queue)
                assert claimed_2 is not None and claimed_2.job.id == job_id_2
                succeeded_2 = await repo.mark_job_succeeded(
                    job_id_2,
                    lease_owner="owner-c",
                    actor_user_id=SYSTEM_USER_ID,
                    request_id="r-empty",
                    audit_events=[],
                )
                assert succeeded_2 is True
                conn = await asyncpg.connect(infra_settings.database_url)
                try:
                    status_2 = await conn.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id_2)
                    assert status_2 == "succeeded"
                    audit_count_2 = await conn.fetchval(
                        "SELECT COUNT(*) FROM audit_events WHERE resource_id = $1", job_id_2
                    )
                    assert audit_count_2 == 0
                finally:
                    await conn.close()
        finally:
            teardown = await asyncpg.connect(infra_settings.database_url)
            try:
                await teardown.execute("DELETE FROM workspaces WHERE id = $1", workspace_b)
            finally:
                await teardown.close()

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
                requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3, workspace_id=None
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

        await _clear_open_blob_reconcile_jobs(infra_settings.database_url, queue=queue)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# full path: run_once claims and SUCCEEDS a real blob_reconcile job; and a
# failing one is marked failed without crashing (source_id IS NULL)
# ---------------------------------------------------------------------------


class _UnusedEmbeddingProvider:
    """blob_reconcile never embeds anything — this fake exists only to
    satisfy WorkerDeps' required field; calling it is itself a test
    failure (a blob_reconcile dispatch that reached embedding would be a
    real bug)."""

    dimensions = 64

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise AssertionError("blob_reconcile must never call the embedding provider")


class _BoomBlobStore:
    """A `BlobStore` whose every method raises — forces `run_blob_reconcile`
    to fail mid-stage so the failure path (`mark_job_failed` on a
    `source_id IS NULL` row) is exercised end to end, not just at the
    dispatch's own defensive RuntimeError."""

    async def delete(self, key: str) -> None:
        raise RuntimeError("boom: store unavailable")

    async def stat(self, key: str) -> None:
        raise RuntimeError("boom: store unavailable")

    def open_write(self, key: str):  # pragma: no cover - never reached in this test
        raise NotImplementedError

    def open_read(self, key: str):  # pragma: no cover - never reached in this test
        raise NotImplementedError

    async def rename(self, src: str, dst: str) -> None:  # pragma: no cover - never reached in this test
        raise NotImplementedError


def _blob_reconcile_worker_settings(*, queue: str) -> Settings:
    return Settings(
        session_secret="a" * 32,
        environment="test",  # type: ignore[arg-type]
        knowledge_job_queue=queue,
        knowledge_job_lease_seconds=3,
        knowledge_job_heartbeat_seconds=1,
        knowledge_worker_poll_seconds=0.1,
        knowledge_blob_orphan_age_seconds=3600,
        # TASK-0012 (§13.7): this fixture's lease (3s) is below
        # KNOWLEDGE_PARSE_TIMEOUT_S's real default (30) — explicit
        # override keeps the < job_lease_seconds invariant satisfied.
        knowledge_parse_timeout_s=1,
    )


def test_reconcile_worker_run_once_claims_and_succeeds_a_real_blob_reconcile_job(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path: Path
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reconcile-full-path")
        finally:
            await setup.close()

        queue = f"reconcile-full-{uuid.uuid4().hex[:10]}"

        async with infra_repository(infra_settings) as repo:
            stale = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=5, content_type="text/plain", quota_bytes=1_000_000
            )
            async with store.open_write(f"{stale.key}.tmp") as writer:
                await writer.write(b"hello")

            # TASK-0011 (g) fix (EXP-0012 class): scoped to THIS test's own workspace —
            # verified defect (risk verify): unscoped, run_once -> run_claimed_job's
            # dispatch swept every workspace in the shared dev database, and the
            # audit_row["workspace_id"] assertion below saw the SEEDED demo workspace
            # instead of this fixture's own workspace.
            job_id = await repo.enqueue_blob_reconcile(
                requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3, workspace_id=workspace_id
            )
            assert job_id is not None

            deps = WorkerDeps(
                repository=repo,
                embedding_provider=_UnusedEmbeddingProvider(),
                settings=_blob_reconcile_worker_settings(queue=queue),
                blob_store=store,
            )
            # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): no backdating
            # -- `stale.created_at` is real (seconds old); `run_once`'s own
            # `now=` seam (threaded to `run_claimed_job` for the
            # `blob_reconcile` dispatch) is what makes it "stale" for THIS
            # in-process call, so a live compose reconciler container
            # sharing this dev database (real wall-clock time) can never
            # see this fresh row as a candidate and race it out from under
            # this test.
            claimed_something = await run_once(
                deps,
                lease_owner="w-full-path",
                now=lambda: stale.created_at + timedelta(seconds=3601),
            )
            assert claimed_something is True

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            status = await conn.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id)
            assert status == "succeeded"
            audit_row = await conn.fetchrow(
                "SELECT workspace_id, actor_user_id, action, after FROM audit_events WHERE resource_id = $1",
                job_id,
            )
            assert audit_row is not None
            assert audit_row["workspace_id"] == workspace_id
            assert audit_row["actor_user_id"] == SYSTEM_USER_ID
            assert audit_row["action"] == "knowledge.blob_reconcile"
        finally:
            await conn.close()

    asyncio.run(_run())


def test_a_failing_blob_reconcile_job_is_marked_failed_with_a_translated_error_and_does_not_crash(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reconcile-failure-path")
        finally:
            await setup.close()

        queue = f"reconcile-fail-{uuid.uuid4().hex[:10]}"

        async with infra_repository(infra_settings) as repo:
            stale = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=5, content_type="text/plain", quota_bytes=1_000_000
            )

            # TASK-0011 (g) fix (EXP-0012 class): scoped to THIS test's own workspace —
            # same reasoning as the sibling test above (run_once-driven, so the job's
            # own scope is what governs the dispatch, not a direct run_blob_reconcile
            # call).
            job_id = await repo.enqueue_blob_reconcile(
                requested_by=SYSTEM_USER_ID, queue=queue, max_attempts=3, workspace_id=workspace_id
            )
            assert job_id is not None

            deps = WorkerDeps(
                repository=repo,
                embedding_provider=_UnusedEmbeddingProvider(),
                settings=_blob_reconcile_worker_settings(queue=queue),
                blob_store=_BoomBlobStore(),  # type: ignore[arg-type]
            )
            # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): no backdating
            # -- see the sibling test above for why.
            claimed_something = await run_once(
                deps,
                lease_owner="w-boom",
                now=lambda: stale.created_at + timedelta(seconds=3601),
            )
            assert claimed_something is True, "run_once must return True — a row WAS claimed, even though it failed"

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            status = await conn.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id)
            assert status == "failed"
            error = await conn.fetchval("SELECT error FROM ingestion_jobs WHERE id = $1", job_id)
            failure_kind = await conn.fetchval("SELECT failure_kind FROM ingestion_jobs WHERE id = $1", job_id)
            assert error is not None
            assert "boom" not in error, "the persisted error must be the translated message, never raw exception text"
            assert "Support code:" in error
            assert failure_kind == "internal"
            audit_count = await conn.fetchval("SELECT COUNT(*) FROM audit_events WHERE resource_id = $1", job_id)
            assert audit_count == 0, "a NULL-source failure writes no audit row (no workspace to scope it to)"
        finally:
            await conn.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# enqueue: idempotent, CLI, scheduler interval
# ---------------------------------------------------------------------------


def test_enqueue_blob_reconcile_is_idempotent_while_one_is_open_and_the_cli_prints_the_job_id_and_executes_nothing(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    queue = f"reconcile-cli-{uuid.uuid4().hex[:10]}"

    async def _setup_and_enqueue_twice() -> None:
        # Defensive — see `_clear_open_blob_reconcile_jobs`'s docstring: the reconcile
        # queue's uniqueness is scoped `(kind, queue)`, so this only ever clears THIS
        # test's own queue, never another consumer's row on a different queue.
        await _clear_open_blob_reconcile_jobs(infra_settings.database_url, queue=queue)

        settings = Settings(
            session_secret="a" * 32,
            environment="test",  # type: ignore[arg-type]
            database_url=infra_settings.database_url,
            knowledge_blob_reconcile_queue=queue,
        )
        from datetime import datetime, timezone

        first_id = await enqueue_blob_reconcile(settings, now=datetime.now(timezone.utc), workspace_id=None)
        assert first_id is not None

        second_id = await enqueue_blob_reconcile(settings, now=datetime.now(timezone.utc), workspace_id=None)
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

    asyncio.run(_clear_open_blob_reconcile_jobs(infra_settings.database_url, queue=queue))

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

    async def _fake_enqueue_reconcile(
        settings: Settings, *, now: object, workspace_id: uuid.UUID | None
    ) -> uuid.UUID | None:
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
