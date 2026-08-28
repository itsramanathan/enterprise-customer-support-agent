"""Static proof of the PII-persistence seam (TASK-0004 c1-6,
`docs/specs/phase2-contracts.md` §1 "Sanitize before persist").

Formulation (stated, not left implicit): every method of
`AsyncpgWorkspaceAgentRepository` whose SQL literal contains `INSERT INTO
knowledge_source_versions` also contains a DIRECT call to
`sanitize(` somewhere in its own AST body (not through a helper one hop
away — `create_source`/`append_source_version` both call
`adapters.knowledge.sanitizer.sanitize` inline, precisely so this
one-hop-free check can certify them without call-graph resolution, the
same E1 limitation `test_read_then_write_atomicity.py`'s own docstring
names for this codebase's discovery tooling).

This is the STATIC half of the proof; `tests/api/test_knowledge_pii_
boundary.py` (`@pytest.mark.infra`) is the live half — reading back the
actual bytes Postgres holds for seeded PII. Neither replaces the other:
this file can prove the SEAM exists at every version-row INSERT site
without a database; only the live test can prove the seam actually
scrubs a wire value that reaches disk.

`stage_chunks` (writes `knowledge_chunks`, not `knowledge_source_versions`)
is deliberately OUT of this formulation's scope: chunk text is derived
from a version's already-sanitized `content` column
(`InlineIngestionRunner` loads it via `get_source_version` and chunks
that, never raw request input), so there is no second sanitize-call site
to require there — see `tests/api/test_knowledge_pii_boundary.py`'s
`chunk_rows` assertions for the live proof that this derivation actually
holds.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_PATH = REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "repository.py"


def _repository_class() -> ast.ClassDef:
    tree = ast.parse(REPOSITORY_PATH.read_text(encoding="utf-8"))
    return next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository"
    )


def _method_source_contains_sql_insert_into(method: ast.AsyncFunctionDef, table: str) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if f"INSERT INTO {table}" in node.value:
                return True
    return False


def _method_calls_sanitize_directly(method: ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "sanitize":
                return True
            if isinstance(func, ast.Attribute) and func.attr == "sanitize":
                return True
    return False


def _methods_inserting_into_knowledge_source_versions() -> list[ast.AsyncFunctionDef]:
    cls = _repository_class()
    return [
        n
        for n in cls.body
        if isinstance(n, ast.AsyncFunctionDef)
        and _method_source_contains_sql_insert_into(n, "knowledge_source_versions")
    ]


def test_discovery_of_version_inserting_methods_is_non_vacuous() -> None:
    """structural-only: a non-vacuity guard for
    `test_every_version_inserting_method_calls_sanitize_directly` below —
    it and that test share the same AST-walking discovery helper
    (`_methods_inserting_into_knowledge_source_versions`), and its only
    job is making sure that helper can't silently find nothing and pass
    the real check by vacuous truth. No product-code behaviour to pair
    with, same shape as `test_provider_adapters_category_is_non_vacuous`
    elsewhere in this directory."""
    methods = _methods_inserting_into_knowledge_source_versions()
    assert methods, (
        "expected at least one AsyncpgWorkspaceAgentRepository method to INSERT INTO "
        "knowledge_source_versions at HEAD (create_source, append_source_version) — a change "
        "that moved these writes elsewhere would silently defeat this invariant if it found nothing"
    )


def test_every_version_inserting_method_calls_sanitize_directly() -> None:
    violations = [
        m.name for m in _methods_inserting_into_knowledge_source_versions() if not _method_calls_sanitize_directly(m)
    ]
    assert not violations, (
        f"repository method(s) INSERT INTO knowledge_source_versions without a direct "
        f"sanitize(...) call in their own body — a new/edited persistence path bypassing "
        f"the PII seam (phase2-contracts.md §1): {violations}"
    )


def test_a_method_that_inserts_without_sanitizing_is_detected_red() -> None:
    """RED-case fixture — a synthetic method, never the real class."""
    source = '''
class _Fixture:
    async def unsafe_write(self, connection):
        await connection.execute("INSERT INTO knowledge_source_versions (content) VALUES ($1)", raw_text)

    async def safe_write(self, connection):
        cleaned = sanitize(raw_text)
        await connection.execute("INSERT INTO knowledge_source_versions (content) VALUES ($1)", cleaned)
'''
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    methods = [
        n
        for n in cls.body
        if isinstance(n, ast.AsyncFunctionDef)
        and _method_source_contains_sql_insert_into(n, "knowledge_source_versions")
    ]
    assert {m.name for m in methods} == {"unsafe_write", "safe_write"}
    violations = [m.name for m in methods if not _method_calls_sanitize_directly(m)]
    assert violations == ["unsafe_write"]
