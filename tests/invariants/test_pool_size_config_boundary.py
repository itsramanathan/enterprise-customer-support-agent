"""TASK-0004 follow-up (group (a) review): `asyncpg.create_pool(...)`
call sites under `src/enterprise_support_agent` must not pass a numeric
literal for `min_size`/`max_size` — those two values are `Settings`
fields (`database_pool_min_size`/`database_pool_max_size`,
`api/config.py`), resolved through the one env-var/`.env`/declared-
default precedence every other config value uses, never a literal at the
call site (the same rule `config.py`'s module docstring already states
for model ids, applied here to pool sizing).

AST, not grep: a literal `min_size=0` has to be distinguished from a
`Settings`-derived expression like `settings.database_pool_min_size`
syntactically, which a text search can't do reliably.

Non-vacuity first (EXP-0006): `test_create_pool_call_sites_are_discovered_at_head`
anchors discovery to the six known call sites (`api/main.py`,
`api/seed.py`, TASK-0010's `knowledge/ingestion_worker.py`, TASK-0010
group (c)'s `knowledge/sync_due.py` — a one-shot CLI/scheduler-enqueue
process with the exact same "opens its own short-lived pool" reasoning
as `ingestion_worker.py` — and TASK-0011's `knowledge/blob_reconcile.py`,
the identical one-shot CLI/scheduler-enqueue shape for the
`blob_reconcile` job kind, and [P-E2E]'s `maintenance/prune_e2e.py`, the same
one-shot shape for the e2e-residue prune) before the no-literals check is trusted to
mean anything.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"


@dataclass(frozen=True)
class CreatePoolCall:
    module: str
    lineno: int
    literal_kwargs: tuple[str, ...]  # kwarg names whose value is a numeric ast.Constant


def _iter_create_pool_calls(root: Path) -> list[CreatePoolCall]:
    found: list[CreatePoolCall] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "create_pool"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "asyncpg"
            ):
                continue
            literal_kwargs = tuple(
                kw.arg
                for kw in node.keywords
                if kw.arg in ("min_size", "max_size")
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, (int, float))
            )
            found.append(
                CreatePoolCall(
                    module=str(path.relative_to(root)),
                    lineno=node.lineno,
                    literal_kwargs=literal_kwargs,
                )
            )
    return found


def test_create_pool_call_sites_are_discovered_at_head() -> None:
    """structural-only: universal-invariant AST discovery over product
    source, non-vacuity guard for the behavioural check below (same class
    as test_connection_pool_boundary.py's non-vacuity tests) — no runtime
    path exercises "the scanner found these call sites" any other way."""
    calls = _iter_create_pool_calls(SRC_ROOT)
    modules = {c.module for c in calls}
    assert modules == {
        "api/main.py",
        "api/seed.py",
        "knowledge/ingestion_worker.py",
        "knowledge/sync_due.py",
        "knowledge/blob_reconcile.py",
        # Harness batch unit [P-E2E]: the e2e-residue prune CLI — a one-shot
        # process with its own short-lived pool, blob_reconcile.py's shape,
        # sized from the same two Settings fields (reviewed here, same rule).
        "maintenance/prune_e2e.py",
    }, (
        f"expected exactly the six known asyncpg.create_pool(...) call sites, found {modules} — "
        "discovery broken (or a new call site landed and needs the same review), not proof nothing "
        "needs checking"
    )


# api/seed.py: a standalone dev script (no request lifecycle, no app to
# share `api/main.py`'s pool with) that deliberately wants a bounded,
# single-connection footprint regardless of whatever DATABASE_POOL_MAX_SIZE
# is set to for the app — routing it through the same Settings fields
# would couple two independent sizing decisions for no benefit. Kept as an
# explicit, named, one-entry allowlist (same shape as
# test_connection_pool_boundary.py's `_ALLOWED_CONNECT_SITES`) rather than
# silently excluded, so a second literal call site elsewhere still fails.
_ALLOWED_LITERAL_SITES: frozenset[str] = frozenset({"api/seed.py"})


def test_no_create_pool_call_passes_a_numeric_literal_for_pool_size() -> None:
    """structural-only: the real check — universal-invariant AST scan over
    product source under src/enterprise_support_agent, same class as
    test_connection_pool_boundary.py's grep-based equivalent. No runtime
    path exercises "no stray pool-size literals" any other way."""
    calls = _iter_create_pool_calls(SRC_ROOT)
    offenders = {
        f"{c.module}:{c.lineno}": c.literal_kwargs
        for c in calls
        if c.literal_kwargs and c.module not in _ALLOWED_LITERAL_SITES
    }
    assert not offenders, (
        f"asyncpg.create_pool(...) call site(s) pass a numeric literal for min_size/max_size: "
        f"{offenders} — pool sizes are Settings fields "
        "(database_pool_min_size/database_pool_max_size), never a literal at the call site"
    )
