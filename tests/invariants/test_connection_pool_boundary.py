"""TASK-0004 prerequisite A1 (plan §4, phase2-contracts.md §9): every
`asyncpg.connect(...)` call site under `src/enterprise_support_agent`
moves to a lifespan-managed `asyncpg.Pool` — per-call connections
structurally can't span the multi-statement transaction atomic activation
(spec §2) needs, the exact shape that produced Phase 1's publish TOCTOU
(`repository.py`'s `publish_draft_config` docstring).

Grep, not AST: the claim is literally "no more `asyncpg.connect(` text in
this tree outside the one place that's still allowed to open connections
directly" — a plain substring search says that precisely and cannot be
fooled by the same shape spelled a different way in the ONE place it's
still legitimate (a short-lived pool's own creation doesn't call
`.connect(` at all; see `_ALLOWED_CONNECT_SITES` below).

Non-vacuity per EXP-0006 (a search returning zero results is not
evidence of a clean tree — it can just as easily mean the search itself
is broken): `test_grep_mechanism_is_non_vacuous_against_a_synthetic_tree`
plants exactly one `asyncpg.connect(` call under a throwaway tree and
proves the same substring scan this file's real check uses actually
finds it, before the real check is trusted to report zero.
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"

# Every file under src/enterprise_support_agent still permitted to call
# `asyncpg.connect(` directly, and why. Empty at HEAD once the pool lands
# everywhere it needs to (repository.py, seed.py, routes/health.py all
# move to pool.acquire()/asyncpg.create_pool — see api/main.py's lifespan,
# api/seed.py's own short-lived pool, and routes/health.py's readiness
# check against the app pool). Kept as an explicit, named, empty allowlist
# rather than deleting the mechanism entirely: a future legitimate
# exception (e.g. a one-off migration/ops script that intentionally wants
# a single throwaway connection) has a place to be recorded honestly
# instead of silently weakening this grep.
_ALLOWED_CONNECT_SITES: frozenset[str] = frozenset()


def _grep_connect_sites(root: Path) -> dict[str, int]:
    """{path-relative-to-root: count of `asyncpg.connect(` occurrences},
    `.py` files only, `__pycache__` excluded. Relative to `root` itself
    (not the repo root) so this also works against a synthetic tmp_path
    tree that has no relationship to the real repo's filesystem location."""
    hits: dict[str, int] = {}
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        count = path.read_text(encoding="utf-8").count("asyncpg.connect(")
        if count:
            hits[str(path.relative_to(root))] = count
    return hits


def test_grep_mechanism_is_non_vacuous_against_a_synthetic_tree(tmp_path: Path) -> None:
    """structural-only: universal-invariant text-scan discovery over
    product source — the same class of check as
    test_read_then_write_atomicity.py's structural-only tests (AST
    instead of grep, same reason: proving the SCANNER works, not
    behaviour any runtime path exercises)."""
    planted = tmp_path / "src" / "enterprise_support_agent" / "somewhere.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(
        "import asyncpg\n\nasync def f():\n    return await asyncpg.connect('x')\n",
        encoding="utf-8",
    )
    hits = _grep_connect_sites(tmp_path / "src" / "enterprise_support_agent")
    assert hits, "the grep mechanism found nothing in a tree that plants exactly one call site — broken, not clean"


def test_empty_tree_has_no_false_positive() -> None:
    """structural-only: same reason as
    test_grep_mechanism_is_non_vacuous_against_a_synthetic_tree — proving
    the scanner, not exercising a runtime path."""
    # `domain/` is pure business logic with no DB access at all (ports and
    # adapters own I/O in this codebase's layering) — confirmed empty by
    # `git grep -l asyncpg.connect src/enterprise_support_agent/domain`
    # returning nothing.
    hits = _grep_connect_sites(SRC_ROOT / "domain")
    assert hits == {}


def test_no_asyncpg_connect_call_sites_remain_outside_the_allowlist() -> None:
    """structural-only: the real check — universal-invariant text-scan
    over product source under src/enterprise_support_agent, same class as
    test_read_then_write_atomicity.py's AST-based repository_classes
    non-vacuity guards. No runtime path exists to exercise "no stray
    connect call sites" any other way."""
    hits = _grep_connect_sites(SRC_ROOT)
    unexpected = {path: count for path, count in hits.items() if path not in _ALLOWED_CONNECT_SITES}
    assert not unexpected, (
        "asyncpg.connect(...) call site(s) found outside the allowlist — every one of these must "
        f"move to pool.acquire() (repository/health) or its own short-lived asyncpg.create_pool "
        f"(seed.py): {unexpected}"
    )
