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

import pytest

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


# ---------------------------------------------------------------------------
# TASK-0013 (phase2-contracts.md §17.1): KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS.
#
# Placed here rather than in test_file_processing_settings.py (which the
# brief named) because that file is outside subtask 0013.1's owned_paths;
# the substance — default pin, .env.example/docstring agreement, and the
# fail-closed refusals — is identical, and mirrors that file's shape.
# ---------------------------------------------------------------------------

CONFIG_PY = REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "config.py"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

# field name -> the ONE value that must appear identically in three places:
# the Settings default, `.env.example`'s commented line, and config.py's
# module-docstring "(default: N)" entry. §17.1 forbids a fourth copy at the
# call site.
#
# TASK-0015.6 (§15.10) adds the URL-sync/embedding numerics below. The
# three string fields KNOWLEDGE_EMBEDDING_BASE_URL / _MODEL / _API_KEY
# are deliberately NOT pinned here: their default is `None` (DEC-04 —
# there is no safe literal for any of them), so there is no value to hold
# identical across three places. They still get a module-docstring entry
# and a blank `.env.example` line; the "no literal under src/" rule is
# proved by `test_embedding_provider_selection.py` instead.
_PINNED_SETTINGS_DEFAULTS = {
    "knowledge_preview_text_max_chars": 2000,
    # TASK-0015 (phase2-contracts.md §15.10)
    "knowledge_embedding_timeout_s": 30.0,
    "knowledge_embedding_batch_size": 32,
    "knowledge_crawl_concurrency": 4,
    "knowledge_crawl_per_host": 1,
    "knowledge_crawl_page_attempts": 3,
    "knowledge_crawl_wall_clock_s": 1800,
    "knowledge_crawl_max_pages": 200,
}


def test_pinned_settings_defaults_match_the_contract() -> None:
    settings = Settings(session_secret="a" * 32)
    for field, expected in _PINNED_SETTINGS_DEFAULTS.items():
        assert getattr(settings, field) == expected, field


def test_pinned_settings_defaults_match_env_example_and_docstring() -> None:
    env_text = ENV_EXAMPLE.read_text(encoding="utf-8")
    config_text = CONFIG_PY.read_text(encoding="utf-8")
    for field, expected in _PINNED_SETTINGS_DEFAULTS.items():
        env_var = field.upper()
        match = re.search(rf"^# {env_var}=(.+)$", env_text, re.MULTILINE)
        assert match, f"{env_var} has no commented default line in .env.example"
        assert match.group(1).strip() == str(expected), field

        doc = re.search(rf"{env_var}\b.*?\(default:\s*([^)]+)\)", config_text, re.DOTALL)
        assert doc, f"no docstring '(default: ...)' entry found for {env_var}"
        assert doc.group(1).strip() == str(expected), field


def test_preview_text_max_chars_env_var_name_is_the_contract_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS", "17")
    assert Settings(session_secret="a" * 32).knowledge_preview_text_max_chars == 17


@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_preview_text_max_chars_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_preview_text_max_chars"):
        Settings(session_secret="a" * 32, knowledge_preview_text_max_chars=value)


def test_preview_text_max_chars_above_max_content_chars_is_refused() -> None:
    """Fail closed, exactly like KNOWLEDGE_PARSE_MAX_CHARS' own `<=`
    refusal (§13.7): a preview cap above the ceiling on stored content
    could never bind, so accepting it would promise a preview larger than
    any version can hold."""
    # knowledge_parse_max_chars carries the same `<=` refusal against
    # knowledge_max_content_chars and its default (200_000) would trip
    # first, so it is lowered alongside — this test is about the preview
    # cap's refusal, not about re-proving §13.7's.
    with pytest.raises(ValueError, match="knowledge_preview_text_max_chars"):
        Settings(
            session_secret="a" * 32, knowledge_max_content_chars=100,
            knowledge_parse_max_chars=100, knowledge_preview_text_max_chars=101,
        )
    settings = Settings(
        session_secret="a" * 32, knowledge_max_content_chars=100,
        knowledge_parse_max_chars=100, knowledge_preview_text_max_chars=100,
    )
    assert settings.knowledge_preview_text_max_chars == 100
