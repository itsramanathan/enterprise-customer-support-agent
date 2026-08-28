"""Static invariant for TASK-0010 group (d) (`docs/specs/phase2-contracts.md`
§11.2, ADR 0038): every job-stage write the pipeline (`adapters/knowledge/
ingestion_pipeline.py::run_claimed_job`) calls must be safe to run twice —
re-running a half-staged job (a worker crashes after staging some chunks
but before activating, and a recovering claimant re-runs the same
version) must yield the identical chunk set, never a duplicate row or a
unique-constraint failure — and every write/read-gate that follows a
lease claim must be guarded by that lease, so a caller whose lease was
lost to a recovering claimant can never clobber the recovering
claimant's own progress.

Two properties, both proven structurally over `api/repository.py`'s
`AsyncpgWorkspaceAgentRepository` (AST, never a runtime call — no
product code exercises "the SQL text contains X" any other way):

1. `stage_chunks`/`copy_chunks` both write via `ON CONFLICT
   (source_version_id, ordinal) DO NOTHING` (regex-over-string-constant,
   found by AST). The LIVE half of this claim — a real re-run of a
   half-staged version against Postgres actually produces the identical
   `knowledge_chunks` set, not just "the SQL text looks idempotent" — is
   `tests/api/test_ingestion_worker.py` (`@pytest.mark.infra`, TASK-0010
   group (b)); this file is the static companion, not a duplicate of it.

2. `activate_version`'s job-success UPDATE, `mark_job_failed`, and
   `heartbeat_job` each carry a `lease_owner = ... AND status =
   'running'` guard somewhere in their body — either directly on the
   UPDATE they perform, or on a `SELECT ... FOR UPDATE` that gates
   whether the UPDATE runs at all within the same transaction
   (`mark_job_failed`'s shape). Either shape closes the same defect: a
   write from a lease-losing caller can never land after a recovering
   claimant has taken over the row.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_PATH = REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "repository.py"

_STAGE_WRITE_METHODS = ("stage_chunks", "copy_chunks")
_LEASE_GUARDED_METHODS = ("activate_version", "mark_job_failed", "heartbeat_job")


def _string_literals(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _repo_tree() -> ast.Module:
    return ast.parse(REPOSITORY_PATH.read_text(encoding="utf-8"))


def _method(tree: ast.Module, class_name: str, method_name: str) -> ast.AsyncFunctionDef:
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == method_name)


# --- (1) stage writes are idempotent -----------------------------------------


def test_stage_write_methods_are_discovered_and_non_empty() -> None:
    """structural-only, non-vacuity guard (same class as
    test_knowledge_activation_atomicity.py's discovery test): each method
    must exist and contain at least one SQL string literal, or the
    ON-CONFLICT check below would be vacuously true."""
    tree = _repo_tree()
    for name in _STAGE_WRITE_METHODS:
        literals = _string_literals(_method(tree, "AsyncpgWorkspaceAgentRepository", name))
        assert literals, f"{name} has no string-literal SQL at HEAD — discovery would be vacuous"


def test_stage_chunks_and_copy_chunks_use_on_conflict_do_nothing() -> None:
    """structural-only: universal-invariant AST scan over
    api/repository.py, same class as
    test_knowledge_activation_atomicity.py's CAS-literal scan. No runtime
    path exercises "these writes are idempotent" any other way; the LIVE
    half (a real re-run yields the identical chunk set) is
    tests/api/test_ingestion_worker.py under @pytest.mark.infra."""
    tree = _repo_tree()
    violations = []
    for name in _STAGE_WRITE_METHODS:
        literals = _string_literals(_method(tree, "AsyncpgWorkspaceAgentRepository", name))
        if not any("ON CONFLICT (source_version_id, ordinal) DO NOTHING" in lit for lit in literals):
            violations.append(name)
    assert not violations, (
        f"{violations}: chunk stage writes must be idempotent via "
        "ON CONFLICT (source_version_id, ordinal) DO NOTHING — re-running a half-staged "
        "job must yield the identical chunk set, not a duplicate row or a constraint failure"
    )


def test_a_stage_write_missing_on_conflict_is_detected_red() -> None:
    """RED-case fixture — a synthetic method, never the real repository."""
    source = (
        "class _Fixture:\n"
        "    async def stage_chunks(self, connection):\n"
        "        await connection.executemany(\n"
        "            'INSERT INTO knowledge_chunks (id, ordinal, text) VALUES ($1, $2, $3)',\n"
        "            []\n"
        "        )\n"
    )
    tree = ast.parse(source)
    literals = _string_literals(_method(tree, "_Fixture", "stage_chunks"))
    assert literals, "fixture must actually contain a SQL literal for this test to mean anything"
    assert not any("ON CONFLICT (source_version_id, ordinal) DO NOTHING" in lit for lit in literals)


# --- (2) post-claim writes are guarded by the caller's own lease -------------


def _has_lease_owner_running_guard(literals: list[str]) -> bool:
    return any("lease_owner" in lit and "'running'" in lit for lit in literals)


def test_lease_guarded_methods_are_discovered_and_non_empty() -> None:
    """structural-only, non-vacuity guard — same reasoning as
    test_stage_write_methods_are_discovered_and_non_empty above."""
    tree = _repo_tree()
    for name in _LEASE_GUARDED_METHODS:
        literals = _string_literals(_method(tree, "AsyncpgWorkspaceAgentRepository", name))
        assert literals, f"{name} has no string-literal SQL at HEAD — discovery would be vacuous"


def test_post_claim_writes_are_guarded_by_lease_owner_and_running_status() -> None:
    """structural-only: universal-invariant AST scan, same class as
    test_knowledge_activation_atomicity.py's single-writer scan. Accepts
    either shape this codebase actually uses: the guard directly on the
    UPDATE (`heartbeat_job`, `activate_version`'s job-success UPDATE), or
    on a preceding `SELECT ... FOR UPDATE` within the same transaction
    that gates whether the UPDATE runs at all (`mark_job_failed`)."""
    tree = _repo_tree()
    violations = []
    for name in _LEASE_GUARDED_METHODS:
        literals = _string_literals(_method(tree, "AsyncpgWorkspaceAgentRepository", name))
        if not _has_lease_owner_running_guard(literals):
            violations.append(name)
    assert not violations, (
        f"{violations}: every post-claim write/read-gate must include a `lease_owner = ... AND "
        "status = 'running'` guard (on the UPDATE itself, or on a preceding SELECT ... FOR UPDATE "
        "in the same transaction) — otherwise a caller whose lease was lost to a recovering "
        "claimant could still write after the recovering claimant has taken over the row"
    )


def test_a_method_missing_the_lease_owner_guard_is_detected_red() -> None:
    """RED-case fixture — a synthetic method, never the real repository."""
    source = (
        "class _Fixture:\n"
        "    async def mark_job_failed(self, connection, job_id):\n"
        "        await connection.execute(\n"
        "            \"UPDATE ingestion_jobs SET status = 'failed' WHERE id = $1\", job_id\n"
        "        )\n"
    )
    tree = ast.parse(source)
    literals = _string_literals(_method(tree, "_Fixture", "mark_job_failed"))
    assert literals, "fixture must actually contain a SQL literal for this test to mean anything"
    assert not _has_lease_owner_running_guard(literals)
