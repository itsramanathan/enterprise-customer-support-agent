"""INV-DATA-0002's proof. Fix 02b: `persistent_entities` (fix 02) went from
present: false to present: true once discovery learned to parse
`op.execute("CREATE TABLE ...")` (this repo's actual migration style —
`op.create_table(...)` alone found nothing). This is the covering
invariant §3 requires now that the category is present: true.

The property: every discovered table is tenancy-scoped one of three ways —
(a) directly workspace-scoped (its CREATE TABLE statement declares a
`workspace_id` column — the tenancy convention `api/tenancy.py`'s module
docstring states, "workspace_id in a path is a claim, never a fact," and
the same discipline applies to the column that backs it); (b)
indirectly scoped via an FK chain that transitively reaches a
directly-scoped table (TASK-0004 group (b): `knowledge_source_versions`
and `ingestion_jobs` carry no `workspace_id` of their own — the contract
(`docs/specs/phase2-contracts.md` §1) scopes them through
`source_id REFERENCES knowledge_sources`, which IS workspace-scoped, so
every row is reachable from exactly one workspace via that FK, RLS or no
RLS); or (c) one of the two explicitly-global tables (`users`,
`workspaces` — identity/tenancy roots that predate any workspace-scoped
row and cannot be scoped to one). A new table added with none of the
three fails here — the exact "ships with zero universal coverage and
nothing complains" gap fix 02 exists to close, now extended to the schema
layer.

FK-chain resolution (b) is deliberately NOT a table-name allowlist like
GLOBAL_TABLES: it re-derives scoping from each table's own `REFERENCES`
clauses every run, so a future table that claims indirect scoping but
whose FK doesn't actually reach a workspace-scoped table is caught, not
silently trusted.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from ._discovery import _CREATE_TABLE_RE, _module_string_constants_for_discovery, _resolve_string_expr

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"

# Tables that predate any workspace (identity/tenancy roots) and cannot be
# workspace-scoped by construction — an explicit, named allowlist, not an
# inferred exemption.
GLOBAL_TABLES = frozenset({"users", "workspaces"})

_REFERENCES_RE = re.compile(r"REFERENCES\s+(\w+)\s*\(", re.IGNORECASE)


def _iter_create_table_sql() -> list[tuple[str, str, str]]:
    """(table_name, resolved SQL text, source file relative path) for every
    `op.execute("CREATE TABLE ...")` across migrations/versions/*.py —
    mirrors `_discovery.discover_persistent_entities`'s own matching, but
    keeps the full SQL text (discovery only returns the table name) since
    this invariant needs to inspect the column list."""
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for f in sorted(VERSIONS_DIR.glob("*.py")):
        if f.stem == "__init__":
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        constants = _module_string_constants_for_discovery(tree)
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "op"
                and node.args
            ):
                continue
            sql = _resolve_string_expr(node.args[0], constants)
            if sql is None:
                continue
            match = _CREATE_TABLE_RE.search(sql)
            if match and match.group(1) not in seen:
                seen.add(match.group(1))
                found.append((match.group(1), sql, str(f.relative_to(REPO_ROOT))))
    return found


def _fk_targets(sql: str) -> list[str]:
    """Every table name a `REFERENCES <table> (` clause in this CREATE
    TABLE statement points at (FK columns declared inline, this repo's
    house style — see migrations 0002-0007)."""
    return _REFERENCES_RE.findall(sql)


def _is_transitively_workspace_scoped(
    name: str, tables_by_name: dict[str, str], seen: frozenset[str] = frozenset()
) -> bool:
    """True if `name` has its own `workspace_id` column, or an FK chain
    (however many hops) that reaches a table which does. `seen` guards
    against an (illegitimate) FK cycle looping forever — a cycle simply
    resolves to False rather than raising, since it never actually finds a
    workspace_id column."""
    sql = tables_by_name.get(name)
    if sql is None:
        return False  # references a table not created by any migration on disk
    if "workspace_id" in sql:
        return True
    if name in seen:
        return False
    next_seen = seen | {name}
    return any(_is_transitively_workspace_scoped(target, tables_by_name, next_seen) for target in _fk_targets(sql))


def test_discovery_of_create_table_statements_is_non_vacuous() -> None:
    """structural-only: universal-invariant discovery over migration SQL —
    fix 12's own non-goal explicitly scopes this out ("Rewriting invariant
    discovery — `_discovery.py` is AST over PRODUCT code, which is the
    correct tool for a universal invariant — not in scope"). Tenancy
    scoping is a schema-shape property; there is no runtime call whose
    behaviour would prove a CREATE TABLE statement includes
    `workspace_id`. (fix 12b)"""
    tables = _iter_create_table_sql()
    assert tables, "found zero CREATE TABLE statements under migrations/versions/ — discovery is broken"


def test_every_discovered_table_is_workspace_scoped_directly_indirectly_or_explicitly_global() -> None:
    """structural-only: same reason as
    test_discovery_of_create_table_statements_is_non_vacuous above."""
    tables = _iter_create_table_sql()
    tables_by_name = {name: sql for name, sql, _path in tables}
    violations = []
    for name, sql, path in tables:
        if name in GLOBAL_TABLES:
            continue
        if _is_transitively_workspace_scoped(name, tables_by_name):
            continue
        violations.append((name, path))

    assert not violations, (
        "table(s) with no workspace_id column, no FK chain reaching a workspace_id column, and "
        f"no GLOBAL_TABLES entry: {violations} — either add a workspace_id column (tenancy "
        "convention), add/fix a REFERENCES clause that chains to a workspace-scoped table, or add "
        "the table name to GLOBAL_TABLES with a stated reason it's a genuine identity/tenancy root"
    )


def test_global_tables_allowlist_names_only_tables_that_are_actually_global() -> None:
    """The inverse check: GLOBAL_TABLES must not silently accumulate a
    table that DOES have workspace_id (which would exempt it from scoping
    it actually needs).

    structural-only: same reason as
    test_discovery_of_create_table_statements_is_non_vacuous above."""
    tables = {name: sql for name, sql, _path in _iter_create_table_sql()}
    for name in GLOBAL_TABLES:
        if name in tables:
            assert "workspace_id" not in tables[name], (
                f"{name!r} is in GLOBAL_TABLES but its CREATE TABLE statement has a "
                "workspace_id column — it isn't actually global, remove it from the allowlist"
            )


def test_knowledge_source_versions_and_ingestion_jobs_are_scoped_indirectly_via_source_id() -> None:
    """Pins the specific FK-chain claim `docs/specs/phase2-contracts.md`
    §1 makes for these two tables, rather than only relying on the general
    sweep above — a future migration that renames `knowledge_sources` or
    drops its `workspace_id` column would still fail the general test, but
    this one documents exactly WHICH indirection is being trusted and
    fails with a clearer message if that specific chain breaks.

    structural-only: same reason as
    test_discovery_of_create_table_statements_is_non_vacuous above — reads
    migration SQL text via the same module-level `_iter_create_table_sql`/
    `_fk_targets` helpers, calls no product-code behaviour."""
    tables = {name: sql for name, sql, _path in _iter_create_table_sql()}
    assert "knowledge_sources" in tables, "expected migration 0006 to create knowledge_sources"
    assert "knowledge_source_versions" in tables, "expected migration 0006 to create knowledge_source_versions"
    assert "ingestion_jobs" in tables, "expected migration 0006 to create ingestion_jobs"

    assert "workspace_id" in tables["knowledge_sources"], "knowledge_sources must be directly workspace-scoped"
    assert "workspace_id" not in tables["knowledge_source_versions"], (
        "knowledge_source_versions is expected to scope INDIRECTLY via source_id, not carry its own "
        "workspace_id — if this now fails, the contract or this test's assumption changed and both "
        "need reconciling, not just the assertion flipped"
    )
    assert "workspace_id" not in tables["ingestion_jobs"], (
        "ingestion_jobs is expected to scope INDIRECTLY via source_id, not carry its own workspace_id"
    )

    assert "knowledge_sources" in _fk_targets(tables["knowledge_source_versions"]), (
        "knowledge_source_versions must declare a REFERENCES knowledge_sources(...) FK for the "
        "indirect-scoping chain to hold"
    )
    assert "knowledge_sources" in _fk_targets(tables["ingestion_jobs"]), (
        "ingestion_jobs must declare a REFERENCES knowledge_sources(...) FK for the indirect-scoping "
        "chain to hold"
    )


def test_knowledge_blobs_and_workspace_storage_are_directly_workspace_scoped() -> None:
    """Pins the specific claim TASK-0011 (contracts §12.1, migration
    0009) makes for its two new tables, rather than only relying on the
    general sweep above — same reasoning as the
    knowledge_source_versions/ingestion_jobs pin immediately above this
    one, for the DIRECT-scoping case instead of the indirect one:
    `knowledge_blobs.workspace_id` is `NOT NULL` and `workspace_storage.
    workspace_id` is its PRIMARY KEY — both carry the column themselves
    rather than reaching it through an FK chain (unlike
    `knowledge_source_versions`/`ingestion_jobs`, which scope indirectly
    via `source_id`).

    structural-only: same reason as
    test_discovery_of_create_table_statements_is_non_vacuous above."""
    tables = {name: sql for name, sql, _path in _iter_create_table_sql()}
    assert "knowledge_blobs" in tables, "expected migration 0009 to create knowledge_blobs"
    assert "workspace_storage" in tables, "expected migration 0009 to create workspace_storage"

    assert "workspace_id" in tables["knowledge_blobs"], "knowledge_blobs must be directly workspace-scoped"
    assert "workspace_id" in tables["workspace_storage"], "workspace_storage must be directly workspace-scoped"

    # Restated via the general sweep's own helper, for the exact property
    # the general test proves (rather than just "the column is present").
    assert _is_transitively_workspace_scoped("knowledge_blobs", tables)
    assert _is_transitively_workspace_scoped("workspace_storage", tables)
