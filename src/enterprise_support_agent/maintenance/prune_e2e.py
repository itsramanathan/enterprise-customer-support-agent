"""`python -m enterprise_support_agent.maintenance.prune_e2e --run-id X`
— harness batch unit [P-E2E]: remove, mechanically, what one e2e run left
under the SEEDED Demo Agent.

Why a maintenance CLI and not the product's DELETE route: contracts §1
makes `DELETE .../knowledge/sources/{sid}` a tombstone (`disabled_at`),
never a hard delete — correct for a customer's knowledge, useless for
test residue. e2e/tests/knowledge-files-steps.ts uploads under the seeded
agent (`e2e file upload <RUN_ID>`, `e2e storage summary <RUN_ID>`), which
fix 11's per-run AGENT namespace (`e2e-<run>-*`, deleted by cascade at
teardown) never owns. Measured 2026-09-04: ~4 sources per browser_qa gate
run, 755 rows / 755 blob rows / 2.6 MB of `workspace_storage.used_bytes`
accumulated before a manual prune (which needed transactional DDL to get
past the `knowledge_source_versions.blob_id <-> knowledge_blobs.
source_version_id` FK cycle); 152 rows again by this unit's base sha.

What it does: `WorkspaceAgentRepository.prune_sources_by_title_suffix`
(one transaction: lock the matching sources and their blob rows, break
the FK cycle by nulling the blob side, DELETE the sources so the cascade
takes versions/jobs/chunks/pages, DELETE the blob rows, release exactly
the bytes those rows held) with the blob OBJECTS deleted through the
`BlobStore` port inside that same transaction — the final key and the
`.tmp` key it was staged under — so accounting and objects move together,
the same way the upload/finalize path created them. Never a hand-rolled
`/var/blobs` walk.

Where it runs: INSIDE the compose `app` container
(`docker compose exec -T app python -m ...`, e2e/global-teardown.ts) —
the `blobs` named volume is mounted only on app/worker/reconciler, so a
host-side run could delete rows but never objects. The `app` image must
therefore contain this module (`docker compose up -d --build app` after
pulling it); the teardown's error message says so when it does not.

Refusals, in order, before any connection is opened: a blank run id (it
would match EVERY title — this tool would become `DELETE FROM
knowledge_sources`); `ENVIRONMENT` outside development|test (same
posture as `api/seed.py` and the `inject_failure` seam: a title-keyed
hard delete is dev/test tooling). `--workspace-id` scopes the predicate;
omitted means every workspace, an explicit `None` at the repository
(EXP-0012 class), exactly like `knowledge/blob_reconcile.py`'s
`--workspace`. No match is a documented no-op: nothing written, no object
touched, a zero-count summary line printed.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence

import asyncpg

from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository, WorkspaceAgentRepository
from enterprise_support_agent.domain.knowledge import PruneResult
from enterprise_support_agent.ports.blob_store import BlobStore, temp_key_for

__all__ = [
    "EnvironmentRefusedError",
    "PRUNABLE_ENVIRONMENTS",
    "ensure_prunable_environment",
    "main",
    "prune_run",
]

PRUNABLE_ENVIRONMENTS: tuple[Environment, ...] = (Environment.development, Environment.test)


class EnvironmentRefusedError(RuntimeError):
    """Raised when the prune is invoked outside development|test."""


def ensure_prunable_environment(settings: Settings) -> None:
    if settings.environment not in PRUNABLE_ENVIRONMENTS:
        raise EnvironmentRefusedError(
            f"Refusing to prune: ENVIRONMENT={settings.environment.value!r}, not one of "
            + "|".join(env.value for env in PRUNABLE_ENVIRONMENTS)
            + ". This is a hard delete keyed on a title suffix — dev/test tooling only."
        )


def _require_run_id(run_id: str) -> str:
    if not run_id.strip():
        raise ValueError("run id must not be blank: a blank suffix would match every knowledge source title")
    return run_id


async def prune_run(
    repository: WorkspaceAgentRepository,
    blob_store: BlobStore,
    *,
    run_id: str,
    workspace_id: uuid.UUID | None,
) -> PruneResult:
    """Removes every source whose title ENDS WITH `run_id` (e2e titles
    are `e2e <what> <RUN_ID>`), its versions, blob rows and objects, and
    releases their bytes — see the module docstring. Objects go through
    `blob_store.delete` for the final key and its `temp_key_for` (both
    idempotent by the port's contract: a missing key returns normally),
    invoked by the repository inside its transaction before commit."""
    suffix = _require_run_id(run_id)

    async def _delete_objects(keys: Sequence[str]) -> None:
        for key in keys:
            await blob_store.delete(key)
            await blob_store.delete(temp_key_for(key))

    return await repository.prune_sources_by_title_suffix(
        title_suffix=suffix, workspace_id=workspace_id, delete_objects=_delete_objects
    )


async def _prune_with_settings(settings: Settings, *, run_id: str, workspace_id: uuid.UUID | None) -> PruneResult:
    """Own short-lived pool (this process runs once and exits —
    `knowledge/blob_reconcile.py`'s shape) and its own `LocalBlobStore`
    against `KNOWLEDGE_BLOB_ROOT`, the same root app/worker/reconciler
    construct theirs against."""
    pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
    )
    try:
        repository = AsyncpgWorkspaceAgentRepository(pool=pool)
        blob_store = LocalBlobStore(settings.knowledge_blob_root)
        return await prune_run(repository, blob_store, run_id=run_id, workspace_id=workspace_id)
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="prune_e2e",
        description="Hard-delete every knowledge source whose title ends with an e2e run id, with its "
        "versions, blob rows, blob objects and storage accounting (development|test only).",
    )
    parser.add_argument("--run-id", required=True, help="The e2e run id (E2E_RUN_ID) whose rows to prune.")
    parser.add_argument(
        "--workspace-id",
        type=uuid.UUID,
        default=None,
        help="Scope the prune to this workspace only (default: every workspace).",
    )
    args = parser.parse_args(argv)

    try:
        run_id = _require_run_id(args.run_id)
    except ValueError as exc:
        print(f"prune_e2e: refusing: {exc}", file=sys.stderr)
        return 2

    settings = Settings()
    try:
        ensure_prunable_environment(settings)
    except EnvironmentRefusedError as exc:
        print(f"prune_e2e: {exc}", file=sys.stderr)
        return 2

    configure_logging()
    result = asyncio.run(_prune_with_settings(settings, run_id=run_id, workspace_id=args.workspace_id))
    print(
        f"prune_e2e: run_id={run_id} sources={len(result.source_ids)} blobs={len(result.blob_keys)} "
        f"released_bytes={sum(result.released_bytes_by_workspace.values())}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
