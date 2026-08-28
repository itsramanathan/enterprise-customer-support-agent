"""Guards `migrations/versions/0007_knowledge_chunks_pgvector.py`'s
`knowledge_chunks.embedding vector(N)` literal against drifting from
`Settings.embedding_dimensions`' default (`docs/specs/phase2-contracts.md`
§3: "EMBEDDING_DIMENSIONS is env-backed with default 64").

A migration cannot import app code (see migration 0004's docstring on the
dependency direction: schema is downstream of nothing in `src/`), so the
`vector(64)` in 0007 is necessarily a literal, documented in that
migration's own docstring. This test is the offline seam that keeps the
literal and `Settings`' default from drifting apart — same shape as
`test_config_defaults_drift.py` parsing `migrations/versions/0004...`'s
DDL and comparing it against `routes/v1.py`'s Python defaults.

Deliberately asserts against `Settings.model_fields["embedding_dimensions"]
.default`, not `Settings().embedding_dimensions` — a developer `.env` with
EMBEDDING_DIMENSIONS set would change the latter without changing the
contractual default this test protects, and the drift this test guards
against is specifically default-vs-default.

Runs fully offline: reads the migration file's text, no live database.
"""
from __future__ import annotations

import re
from pathlib import Path

from enterprise_support_agent.api.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_0007 = REPO_ROOT / "migrations" / "versions" / "0007_knowledge_chunks_pgvector.py"

_VECTOR_DIM_RE = re.compile(r"\bvector\((\d+)\)")


def _migration_vector_dimensions(sql: str) -> int:
    match = _VECTOR_DIM_RE.search(sql)
    if not match:
        raise AssertionError(f"Could not find a `vector(N)` column type in {MIGRATION_0007}")
    return int(match.group(1))


def test_migration_0007_vector_dimension_matches_settings_default() -> None:
    sql = MIGRATION_0007.read_text(encoding="utf-8")
    migration_dims = _migration_vector_dimensions(sql)
    settings_default = Settings.model_fields["embedding_dimensions"].default
    assert migration_dims == settings_default == 64, (
        f"migration 0007's vector(N) column ({migration_dims}) must equal "
        f"Settings.embedding_dimensions' default ({settings_default}) and both must equal "
        "the contract's documented default of 64 (docs/specs/phase2-contracts.md §3)"
    )
