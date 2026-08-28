"""TASK-0006 (P2-033), risk claim 5 — the Python and TypeScript database-
identity helpers must compute the exact same value from the exact same
inputs, the same way `test_database_resolver_parity.py` already pins the
compose-defaults DSN template across the two languages.

`enterprise_support_agent.api.database_identity.compute_database_identity`
and `e2e/lib/databaseIdentity.ts`'s `computeDatabaseIdentity` must:
  1. run the SAME two SQL statements (`SYSTEM_IDENTIFIER_SQL`/
     `CURRENT_DATABASE_SQL` constants on both sides), and
  2. hash `f"{system_identifier}:{current_database}"` with sha256,
     truncated to the same length.

Static (regex over the TS source), matching test_database_resolver_parity.py's
own reasoning: this repo's Python suite has no Node dependency otherwise,
and the TS side is a handful of `const`s and one hash call — not logic
worth spinning up a JS interpreter to evaluate. The actual RUNTIME
equivalence (does the real query against the real server produce the
value each side's route/preflight actually uses) is proven live by
tests/invariants/test_e2e_environment_identity.py and
tests/api/test_ready_database_identity.py's infra test — this file's own
guarantee is narrowly "the two source files agree", not "the query
works".
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from enterprise_support_agent.api.database_identity import (
    CURRENT_DATABASE_SQL,
    SYSTEM_IDENTIFIER_SQL,
    compute_database_identity,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
IDENTITY_TS = REPO_ROOT / "e2e" / "lib" / "databaseIdentity.ts"


def _ts_source() -> str:
    assert IDENTITY_TS.exists(), f"{IDENTITY_TS} does not exist — the TS identity helper moved or was deleted"
    return IDENTITY_TS.read_text(encoding="utf-8")


def test_ts_declares_the_same_sql_constants() -> None:
    """structural-only: an AST/regex text comparison of the two SQL literals
    — proving the two source files quote the same string has no runtime
    counterpart of its own. This module's other two tests
    (test_ts_uses_sha256_truncated_to_the_same_length,
    test_python_and_a_reimplemented_ts_algorithm_agree_on_sample_input) call
    `compute_database_identity` and are the behavioural proof that the
    algorithm the SQL feeds actually agrees between languages; the
    end-to-end runtime proof against a real server is
    tests/invariants/test_e2e_environment_identity.py and
    tests/api/test_ready_database_identity.py's infra test."""
    source = _ts_source()

    system_match = re.search(r'SYSTEM_IDENTIFIER_SQL = "([^"]+)"', source)
    current_match = re.search(r'CURRENT_DATABASE_SQL = "([^"]+)"', source)
    assert system_match is not None, "SYSTEM_IDENTIFIER_SQL not found in e2e/lib/databaseIdentity.ts"
    assert current_match is not None, "CURRENT_DATABASE_SQL not found in e2e/lib/databaseIdentity.ts"

    assert system_match.group(1) == SYSTEM_IDENTIFIER_SQL, (
        f"e2e/lib/databaseIdentity.ts's SYSTEM_IDENTIFIER_SQL {system_match.group(1)!r} != Python's "
        f"{SYSTEM_IDENTIFIER_SQL!r} — the two queries have drifted"
    )
    assert current_match.group(1) == CURRENT_DATABASE_SQL, (
        f"e2e/lib/databaseIdentity.ts's CURRENT_DATABASE_SQL {current_match.group(1)!r} != Python's "
        f"{CURRENT_DATABASE_SQL!r} — the two queries have drifted"
    )


def test_ts_uses_sha256_truncated_to_the_same_length() -> None:
    source = _ts_source()

    assert 'createHash("sha256")' in source, (
        "e2e/lib/databaseIdentity.ts no longer hashes with sha256 — must match "
        "compute_database_identity's algorithm"
    )
    length_match = re.search(r"const DIGEST_LENGTH = (\d+);", source)
    assert length_match is not None, "DIGEST_LENGTH constant not found in e2e/lib/databaseIdentity.ts"

    # Python's truncation length is a private module constant (not part of
    # the public contract) — derive it empirically instead of importing an
    # underscored name, the same way this test treats the TS side as data
    # to parse rather than code to import.
    py_example = compute_database_identity("example-instance", "example-db")
    assert int(length_match.group(1)) == len(py_example), (
        f"e2e/lib/databaseIdentity.ts's DIGEST_LENGTH ({length_match.group(1)}) does not match the "
        f"Python side's truncation length ({len(py_example)}) — the two digests would have "
        "different lengths for the same input"
    )


def test_python_and_a_reimplemented_ts_algorithm_agree_on_sample_input() -> None:
    """Cannot execute the TS file itself (no Node dependency in this
    Python suite — see module docstring), so this reimplements exactly
    what `computeDatabaseIdentity` does (`${a}:${b}` then sha256 then hex,
    truncated) from its own source text's shape, and checks it against
    Python's output for the same inputs. A change to either side's
    algorithm that this regex-and-reimplementation cannot see would still
    be caught by test_e2e_environment_identity.py's live cross-language
    comparison (Python's route vs. the TS preflight, over the same real
    server)."""
    source = _ts_source()
    assert "`${systemIdentifier}:${currentDatabase}`" in source, (
        "e2e/lib/databaseIdentity.ts no longer builds `${systemIdentifier}:${currentDatabase}` — "
        "must match Python's f'{system_identifier}:{current_database}'"
    )

    system_identifier = 7678398124422000677
    current_database = "support_agent"
    py_value = compute_database_identity(system_identifier, current_database)

    raw = f"{system_identifier}:{current_database}"
    reimplemented = hashlib.sha256(raw.encode("utf-8")).hexdigest()[: len(py_value)]
    assert py_value == reimplemented
