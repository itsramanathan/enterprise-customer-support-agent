"""INV-DATA-0002's proof. Fix 02b: `persistent_entities` (fix 02) went from
present: false to present: true once discovery learned to parse
`op.execute("CREATE TABLE ...")` (this repo's actual migration style —
`op.create_table(...)` alone found nothing). This is the covering
invariant §3 requires now that the category is present: true.

The property: every discovered table is either workspace-scoped (its
CREATE TABLE statement declares a `workspace_id` column — the tenancy
convention `api/tenancy.py`'s module docstring states, "workspace_id in a
path is a claim, never a fact," and the same discipline applies to the
column that backs it) or is one of the two explicitly-global tables
(`users`, `workspaces` — identity/tenancy roots that predate any
workspace-scoped row and cannot be scoped to one). A new table added
without either property fails here — the exact "ships with zero universal
coverage and nothing complains" gap fix 02 exists to close, now extended
to the schema layer.
"""
from __future__ import annotations

import ast
from pathlib import Path

from ._discovery import _CREATE_TABLE_RE, _module_string_constants_for_discovery, _resolve_string_expr

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"

# Tables that predate any workspace (identity/tenancy roots) and cannot be
# workspace-scoped by construction — an explicit, named allowlist, not an
# inferred exemption.
GLOBAL_TABLES = frozenset({"users", "workspaces"})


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


def test_every_discovered_table_is_workspace_scoped_or_explicitly_global() -> None:
    """structural-only: same reason as
    test_discovery_of_create_table_statements_is_non_vacuous above."""
    tables = _iter_create_table_sql()
    violations = []
    for name, sql, path in tables:
        if name in GLOBAL_TABLES:
            continue
        if "workspace_id" not in sql:
            violations.append((name, path))

    assert not violations, (
        "table(s) with neither a workspace_id column nor a GLOBAL_TABLES entry: "
        f"{violations} — either add a workspace_id column (tenancy convention) or add the "
        "table name to GLOBAL_TABLES with a stated reason it's a genuine identity/tenancy root"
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
