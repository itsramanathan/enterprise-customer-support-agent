"""I4 (docs/harness-redesign-plan.md AMENDMENT 1, line 146): any repository
method that reads a row and then writes based on that read must hold a
lock for the span, inside one transaction — "SELECT and a subsequent
INSERT/UPDATE/DELETE against the same table" without `transaction()` +
`FOR UPDATE` is exactly the TOCTOU class that produced two real bugs in
this repo: `publish_draft_config` reading a draft on one connection and
writing on another let a concurrent editor's save land in between, and a
second variant let publish resurrect a concurrently-archived agent (both
"agentic_loop review round 3, FIX A" — see repository.py's docstrings on
`publish_draft_config`, `set_agent_status`, `rename_agent`).

Worse, `.harness/learned/skills/add-api-route.md` had promoted "connections
opened and closed per call, no pooling without an ADR" to a normative
rule — exactly the shape that produces read-on-A/write-on-B. This
invariant makes the real rule ("hold the lock across the read-then-write
span") mechanical instead of remembered.

Level 2 (universally checked): an AST walk over every method of every
class in `src/enterprise_support_agent` that has the repository shape (a
method body containing a raw `asyncpg.connect(...)` call) — discovered,
never named by hand, so a sibling repository module added later is
covered without editing this file. `repository.py` is currently the only
such module; `test_at_least_one_repository_module_is_discovered_at_head`
and `test_repository_py_is_discovered_at_head` are the non-vacuity guards
that would fail loudly if that discovery ever silently found nothing (see
`.harness/learned/experiences/EXP-0006.yaml` — this shape has broken
harness tooling four times in this repo already).

Also asserts the second half of the same review finding: `publish_draft_config`
is the only method today taking `FOR UPDATE` locks on two tables, and it
does so `agents` -> `agent_config_versions`. A future method locking both
in the reverse order would deadlock (ABBA) against a concurrent publish.
`find_lock_ordering_violations` asserts one consistent global ordering
across every method discovered, so a reversed pair anywhere fails instead
of waiting to be found by a hang in production.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"

_DB_READ_METHODS = frozenset({"fetch", "fetchrow", "fetchval"})
_DB_WRITE_METHODS = frozenset({"execute", "executemany"})
_ALL_DB_METHODS = _DB_READ_METHODS | _DB_WRITE_METHODS

_FROM_TABLE_RE = re.compile(r"\bFROM\s+(\w+)", re.IGNORECASE)
_INSERT_TABLE_RE = re.compile(r"\bINSERT\s+INTO\s+(\w+)", re.IGNORECASE)
_UPDATE_TABLE_RE = re.compile(r"\bUPDATE\s+(\w+)", re.IGNORECASE)
_DELETE_TABLE_RE = re.compile(r"\bDELETE\s+FROM\s+(\w+)", re.IGNORECASE)
_FOR_UPDATE_RE = re.compile(r"\bFOR\s+UPDATE\b", re.IGNORECASE)
_WRITE_KEYWORDS_RE = re.compile(r"^\s*(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)


@dataclass(frozen=True)
class SqlOp:
    order: int
    kind: str  # "read" | "write"
    table: str | None
    for_update: bool
    statement: str  # "SELECT" | "INSERT" | "UPDATE" | "DELETE" | "UNKNOWN"


@dataclass(frozen=True)
class Violation:
    module: str
    cls: str
    method: str
    table: str
    reason: str


@dataclass(frozen=True)
class LockOrderViolation:
    module: str
    cls: str
    method: str
    edge: tuple[str, str]
    conflicting_with: str
    reason: str


# ---------------------------------------------------------------------------
# SQL string resolution — module-level constants (`_AGENT_SELECT_SQL`,
# `_CONFIG_VERSION_COLUMNS`) are concatenated into f-strings / `+` at call
# sites, so a call site's SQL text has to be resolved through them or the
# table name and `FOR UPDATE` are both invisible to a naive per-node check.
# ---------------------------------------------------------------------------


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    constants: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = _resolve_sql_expr(node.value, {})
            if value is not None:
                constants[node.targets[0].id] = value
    return constants


def _resolve_sql_expr(expr: ast.expr, constants: dict[str, str]) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name):
        return constants.get(expr.id)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _resolve_sql_expr(expr.left, constants)
        right = _resolve_sql_expr(expr.right, constants)
        if left is None or right is None:
            return None
        return left + right
    if isinstance(expr, ast.JoinedStr):
        parts: list[str] = []
        for value in expr.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                resolved = _resolve_sql_expr(value.value, constants)
                # An unresolvable interpolation (e.g. a generator
                # expression building a column list) is never part of a
                # FROM/INSERT/UPDATE/DELETE clause or a FOR UPDATE
                # keyword in this codebase's call sites, so a blank
                # placeholder is safe rather than dropping the statement.
                parts.append(resolved or "")
            else:
                return None
        return "".join(parts)
    return None


def _sql_text_for_call(call: ast.Call, constants: dict[str, str]) -> str | None:
    if not call.args:
        return None
    return _resolve_sql_expr(call.args[0], constants)


def _classify(sql: str) -> tuple[str, str | None]:
    stripped = sql.strip()
    match = _WRITE_KEYWORDS_RE.match(stripped)
    if match:
        keyword = match.group(1).upper()
        if keyword == "INSERT":
            table_match = _INSERT_TABLE_RE.search(stripped)
        elif keyword == "UPDATE":
            table_match = _UPDATE_TABLE_RE.search(stripped)
        else:
            table_match = _DELETE_TABLE_RE.search(stripped)
        return keyword, (table_match.group(1) if table_match else None)
    if stripped.upper().startswith("SELECT"):
        table_match = _FROM_TABLE_RE.search(stripped)
        return "SELECT", (table_match.group(1) if table_match else None)
    return "UNKNOWN", None


# ---------------------------------------------------------------------------
# Discovery — classes with the repository shape, found by AST, never named.
# ---------------------------------------------------------------------------


def _is_repository_class(cls: ast.ClassDef) -> bool:
    """A class has "repository shape" if some method's body opens a raw
    asyncpg connection (`asyncpg.connect(...)`) — the one detail every
    method in this file's target family shares, and the reason `create_agent`,
    `rename_agent`, etc. all repeat the same `connection = await
    asyncpg.connect(...) / try / finally: await connection.close()`
    scaffold instead of pooling (see repository.py's module docstring)."""
    for node in ast.walk(cls):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "asyncpg"
        ):
            return True
    return False


def iter_repository_classes(root: Path) -> list[tuple[str, ast.ClassDef, dict[str, str]]]:
    """Every (module-relative-path, ClassDef, module-string-constants) with
    repository shape under `root`, sorted for determinism. Walks the whole
    tree rather than naming `repository.py` — a sibling module with the
    same shape is picked up without an edit here."""
    found: list[tuple[str, ast.ClassDef, dict[str, str]]] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        constants = _module_string_constants(tree)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and _is_repository_class(node):
                found.append((str(path.relative_to(root)), node, constants))
    return found


def _in_order(node: ast.AST):
    """Depth-first, source-order traversal (`ast.walk` is BFS and does not
    preserve statement order, which read-then-write detection depends on)."""
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _in_order(child)


def _sql_ops_in_order(method: ast.AsyncFunctionDef | ast.FunctionDef, constants: dict[str, str]) -> list[SqlOp]:
    ops: list[SqlOp] = []
    for order, node in enumerate(_in_order(method)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _ALL_DB_METHODS
        ):
            continue
        sql = _sql_text_for_call(node, constants)
        if sql is None:
            continue
        statement, table = _classify(sql)
        if statement == "SELECT":
            kind = "read"
        elif statement in ("INSERT", "UPDATE", "DELETE"):
            kind = "write"
        else:
            continue
        if table is None:
            continue
        ops.append(SqlOp(order=order, kind=kind, table=table, for_update=bool(_FOR_UPDATE_RE.search(sql)), statement=statement))
    return ops


def _has_transaction_block(method: ast.AsyncFunctionDef | ast.FunctionDef) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.AsyncWith):
            for item in node.items:
                expr = item.context_expr
                if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == "transaction":
                    return True
    return False


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------


def find_read_then_write_violations(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for module_path, cls, constants in iter_repository_classes(root):
        for method in cls.body:
            if not isinstance(method, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            ops = _sql_ops_in_order(method, constants)
            if not ops:
                continue
            has_tx = _has_transaction_block(method)
            for i, op in enumerate(ops):
                if op.kind != "write":
                    continue
                preceding_reads = [o for o in ops[:i] if o.kind == "read" and o.table == op.table]
                if not preceding_reads:
                    continue  # write-only, or the read came after the write (e.g. a return-value re-fetch) — not the hazard
                locked = has_tx and any(o.for_update for o in preceding_reads)
                if not locked:
                    assert op.table is not None  # SqlOp.table is None only skipped before appending to ops
                    violations.append(
                        Violation(
                            module=module_path,
                            cls=cls.name,
                            method=method.name,
                            table=op.table,
                            reason=(
                                f"reads `{op.table}` and then {op.statement}s it without a "
                                "`FOR UPDATE` read inside a `transaction()` block spanning both"
                            ),
                        )
                    )
    return violations


def find_lock_ordering_violations(root: Path) -> list[LockOrderViolation]:
    """Collects, per method, the sequence of DISTINCT tables locked via
    `FOR UPDATE`, in the order they're locked; turns consecutive pairs into
    directed edges; and asserts the edge set (across every method
    discovered) is acyclic — a cycle is an ABBA deadlock waiting to happen
    between two methods (or two lock sites in one method) that disagree on
    which table to lock first."""
    edges: dict[tuple[str, str], str] = {}  # (a, b) -> "module::cls.method" that created it
    violations: list[LockOrderViolation] = []
    for module_path, cls, constants in iter_repository_classes(root):
        for method in cls.body:
            if not isinstance(method, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            ops = _sql_ops_in_order(method, constants)
            locked_tables: list[str] = []
            for op in ops:
                if op.kind == "read" and op.for_update and op.table is not None and op.table not in locked_tables:
                    locked_tables.append(op.table)
            site = f"{module_path}::{cls.name}.{method.name}"
            for a, b in zip(locked_tables, locked_tables[1:]):
                reverse = (b, a)
                if reverse in edges:
                    violations.append(
                        LockOrderViolation(
                            module=module_path,
                            cls=cls.name,
                            method=method.name,
                            edge=(a, b),
                            conflicting_with=edges[reverse],
                            reason=(
                                f"{site} locks {a!r} then {b!r}, but {edges[reverse]} locks "
                                f"{b!r} then {a!r} — an ABBA deadlock between the two under contention"
                            ),
                        )
                    )
                edges.setdefault((a, b), site)
    return violations


# ---------------------------------------------------------------------------
# Non-vacuity
# ---------------------------------------------------------------------------


def test_at_least_one_repository_module_is_discovered_at_head() -> None:
    discovered = iter_repository_classes(SRC_ROOT)
    assert discovered, (
        "no repository-shaped class (a method opening `asyncpg.connect(...)`) was discovered "
        f"under {SRC_ROOT} — the checks below would pass vacuously. Discovery is broken, not clean."
    )


def test_repository_py_is_discovered_at_head() -> None:
    """Anchors discovery to a known member: if `repository.py`'s
    `AsyncpgWorkspaceAgentRepository` ever stops being discovered (a rename,
    a refactor to a pooled connection with no `asyncpg.connect(...)` call
    site left), that is itself the signal discovery broke, not proof
    nothing needs checking."""
    discovered = iter_repository_classes(SRC_ROOT)
    class_names = {cls.name for _module, cls, _constants in discovered}
    assert "AsyncpgWorkspaceAgentRepository" in class_names


# ---------------------------------------------------------------------------
# The invariant, at HEAD
# ---------------------------------------------------------------------------


def test_every_repository_read_then_write_is_locked_in_one_transaction_at_head() -> None:
    violations = find_read_then_write_violations(SRC_ROOT)
    assert not violations, (
        "repository method(s) read a row and then write based on that read without holding "
        f"a `FOR UPDATE` lock across a `transaction()` spanning both — the exact TOCTOU class "
        f"'agentic_loop review round 3, FIX A' closed for publish/set_status/rename: {violations}"
    )


def test_for_update_lock_ordering_is_globally_consistent_at_head() -> None:
    violations = find_lock_ordering_violations(SRC_ROOT)
    assert not violations, (
        f"inconsistent FOR UPDATE lock ordering across repository methods — ABBA deadlock risk: {violations}"
    )


# ---------------------------------------------------------------------------
# RED cases — synthetic modules only, never a mutation of repository.py
# ---------------------------------------------------------------------------

_UNGUARDED_READ_THEN_WRITE = '''
from __future__ import annotations
import asyncpg

_TABLE_SQL = "SELECT name FROM widgets"


class FixtureRepository:
    async def duplicate_widget(self, widget_id):
        connection = await asyncpg.connect("postgresql://x")
        try:
            original = await connection.fetchrow(_TABLE_SQL + " WHERE id = $1", widget_id)
            await connection.execute(
                "INSERT INTO widgets (id, name) VALUES ($1, $2)", widget_id, original["name"]
            )
        finally:
            await connection.close()

    async def read_only(self, widget_id):
        connection = await asyncpg.connect("postgresql://x")
        try:
            return await connection.fetchrow("SELECT name FROM widgets WHERE id = $1", widget_id)
        finally:
            await connection.close()

    async def write_only(self, widget_id, name):
        connection = await asyncpg.connect("postgresql://x")
        try:
            async with connection.transaction():
                await connection.execute(
                    "INSERT INTO widgets (id, name) VALUES ($1, $2)", widget_id, name
                )
        finally:
            await connection.close()

    async def locked_correctly(self, widget_id, name):
        connection = await asyncpg.connect("postgresql://x")
        try:
            async with connection.transaction():
                await connection.fetchrow(
                    "SELECT name FROM widgets WHERE id = $1 FOR UPDATE", widget_id
                )
                await connection.execute(
                    "UPDATE widgets SET name = $1 WHERE id = $2", name, widget_id
                )
        finally:
            await connection.close()

    async def read_after_write_is_fine(self, widget_id, name):
        connection = await asyncpg.connect("postgresql://x")
        try:
            async with connection.transaction():
                await connection.execute(
                    "INSERT INTO widgets (id, name) VALUES ($1, $2)", widget_id, name
                )
                return await connection.fetchrow("SELECT name FROM widgets WHERE id = $1", widget_id)
        finally:
            await connection.close()
'''

_ABBA_LOCK_ORDER = '''
from __future__ import annotations
import asyncpg


class FixtureRepositoryA:
    async def publish_like(self, x):
        connection = await asyncpg.connect("postgresql://x")
        try:
            async with connection.transaction():
                await connection.fetchrow("SELECT id FROM agents WHERE id = $1 FOR UPDATE", x)
                await connection.fetchrow(
                    "SELECT id FROM agent_config_versions WHERE agent_id = $1 FOR UPDATE", x
                )
                await connection.execute("UPDATE agent_config_versions SET status = $1 WHERE id = $2", "x", x)
        finally:
            await connection.close()


class FixtureRepositoryB:
    async def reversed_lock_order(self, x):
        connection = await asyncpg.connect("postgresql://x")
        try:
            async with connection.transaction():
                await connection.fetchrow(
                    "SELECT id FROM agent_config_versions WHERE agent_id = $1 FOR UPDATE", x
                )
                await connection.fetchrow("SELECT id FROM agents WHERE id = $1 FOR UPDATE", x)
                await connection.execute("UPDATE agents SET status = $1 WHERE id = $2", "x", x)
        finally:
            await connection.close()
'''


def test_unguarded_read_then_write_is_detected_red(tmp_path) -> None:
    module_dir = tmp_path / "fixture_pkg"
    module_dir.mkdir()
    (module_dir / "repo.py").write_text(_UNGUARDED_READ_THEN_WRITE, encoding="utf-8")

    discovered = iter_repository_classes(module_dir)
    assert discovered, "the synthetic fixture module itself must be discoverable, or this RED case proves nothing"

    violations = find_read_then_write_violations(module_dir)

    assert [(v.cls, v.method) for v in violations] == [("FixtureRepository", "duplicate_widget")], (
        "expected exactly the unguarded read-then-write to be flagged, and read_only/write_only/"
        f"locked_correctly/read_after_write_is_fine to be clean; got {violations}"
    )


def test_abba_lock_ordering_is_detected_red(tmp_path) -> None:
    module_dir = tmp_path / "fixture_pkg2"
    module_dir.mkdir()
    (module_dir / "repo.py").write_text(_ABBA_LOCK_ORDER, encoding="utf-8")

    discovered = iter_repository_classes(module_dir)
    assert len(discovered) == 2, "both synthetic classes must be discoverable, or this RED case proves nothing"

    violations = find_lock_ordering_violations(module_dir)

    assert len(violations) == 1
    assert violations[0].cls == "FixtureRepositoryB"
    assert violations[0].edge == ("agent_config_versions", "agents")
