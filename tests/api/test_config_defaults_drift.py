"""Guards against `routes/v1.py`'s DEFAULT_INSTRUCTIONS/DEFAULT_TEMPERATURE
/DEFAULT_GUARDRAILS drifting from `agent_config_versions`' column
defaults in `migrations/versions/0004_agent_config_versions.py`.

Round-3 agentic_loop review: v1.py's own comment argued the DB defaults
are "never exercised" (every INSERT this codebase makes supplies
explicit values) so there's no drift hazard — the reviewer rejected that
reasoning specifically. An unexercised default IS the hazard: a future
seed script, backfill, ops-run INSERT, or `ALTER COLUMN ... SET DEFAULT`
picks up the DB value, silently disagrees with the API contract, and
nothing fails today to catch it. This test is that catch. It's cheap
(parse the same file test_migration_immutability.py already parses) so
there's no reason to leave the hazard undetected.

Runs fully offline: reads the migration file's text, no live database
and no dependency on the migration's own DDL executing anywhere.
"""
from __future__ import annotations

import re
from pathlib import Path

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.routes.v1 import DEFAULT_GUARDRAILS, DEFAULT_INSTRUCTIONS, DEFAULT_TEMPERATURE

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_0004 = REPO_ROOT / "migrations" / "versions" / "0004_agent_config_versions.py"
MIGRATION_0008 = REPO_ROOT / "migrations" / "versions" / "0008_ingestion_jobs_durable.py"


def _column_default(sql: str, column: str) -> str:
    # `.*?` rather than `[^,]*`: a column's type can itself contain a
    # comma on the same line (NUMERIC(3,2)), which a comma-excluding
    # class would stop at before ever reaching DEFAULT.
    match = re.search(rf"^\s*{column}\b.*?\bDEFAULT\s+([^\n,]+?)\s*,\s*$", sql, re.MULTILINE)
    if not match:
        raise AssertionError(f"Could not find a DEFAULT clause for column {column!r} in {MIGRATION_0004}")
    return match.group(1).strip()


def test_default_instructions_matches_the_migrations_column_default() -> None:
    sql = MIGRATION_0004.read_text(encoding="utf-8")
    assert _column_default(sql, "instructions") == "''"
    assert DEFAULT_INSTRUCTIONS == ""


def test_default_temperature_matches_the_migrations_column_default() -> None:
    sql = MIGRATION_0004.read_text(encoding="utf-8")
    assert _column_default(sql, "temperature") == "0.20"
    assert DEFAULT_TEMPERATURE == 0.20


def test_default_guardrails_matches_the_migrations_column_default() -> None:
    sql = MIGRATION_0004.read_text(encoding="utf-8")
    assert _column_default(sql, "guardrails") == "'{}'::jsonb"
    assert DEFAULT_GUARDRAILS == {}


def test_migration_0008_max_attempts_backfill_matches_settings_default() -> None:
    """TASK-0010 (phase2-contracts.md §11.1): migration 0008's
    `INGESTION_JOB_MAX_ATTEMPTS_BACKFILL` module constant — the
    `max_attempts` column's `DEFAULT`, which backfills existing rows —
    must never drift from `Settings.knowledge_job_max_attempts`'s
    default. Same shape as `test_embedding_dimensions_drift.py` for
    migration 0007's `vector(N)` literal: a migration cannot import app
    code (migration 0004's docstring), so the two are necessarily
    separate literals kept from drifting apart only by this test."""
    namespace: dict[str, object] = {}
    exec(  # noqa: S102 - reads this repo's own migration file, not user input
        compile(MIGRATION_0008.read_text(encoding="utf-8"), str(MIGRATION_0008), "exec"),
        namespace,
    )
    migration_backfill = namespace["INGESTION_JOB_MAX_ATTEMPTS_BACKFILL"]
    settings_default = Settings.model_fields["knowledge_job_max_attempts"].default
    assert migration_backfill == settings_default == 3, (
        f"migration 0008's INGESTION_JOB_MAX_ATTEMPTS_BACKFILL ({migration_backfill}) must equal "
        f"Settings.knowledge_job_max_attempts' default ({settings_default}) and both must equal "
        "the contract's documented default of 3 (docs/specs/phase2-contracts.md §11.3)"
    )
