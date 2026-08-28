"""Static invariant for TASK-0008 (P2-037): every `mark_job_failed(...)`
call site in `src/` must pass `error=translate(...)` — never `str(exc)`,
a literal, or any other expression. This is the structural half of the
task's strategy (`.harness/tasks/TASK-0008.analysis.yaml`): a filter for
the one observed string (`KNOWLEDGE_INGESTION_FAILURE_INJECTION=true`)
would leave every OTHER exception free to leak its own internals; this
check instead makes it impossible to add a new failed-job call site that
skips the translator, by discovering every call site via AST (never named
by hand — the same "discover from the source of truth, not a hand-kept
list" discipline `tests/invariants/_discovery.py` uses for routes) and
asserting the `error=` keyword is a `translate(...)` call.

Kept deliberately structural-only: it does not evaluate what `translate`
returns (that's `tests/adapters/test_ingestion_runner.py`'s job) — only
that the call site routes through it at all.
"""
from __future__ import annotations

import ast
from pathlib import Path

_SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "enterprise_support_agent"


def _iter_source_files() -> list[Path]:
    return sorted(p for p in _SRC_ROOT.rglob("*.py") if "__pycache__" not in p.parts)


def _mark_job_failed_calls(tree: ast.AST) -> list[ast.Call]:
    """`ast.Call` nodes that are calls to a `mark_job_failed` attribute
    (`self.repository.mark_job_failed(...)`, `repo.mark_job_failed(...)`,
    etc.) — never a `def mark_job_failed(...)` definition, which is a
    different AST node type entirely and is not matched here."""
    calls = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "mark_job_failed"
        ):
            calls.append(node)
    return calls


def _error_keyword_is_a_translate_call(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg != "error":
            continue
        value = kw.value
        if not isinstance(value, ast.Call):
            return False
        func = value.func
        # `translate(...)` (imported directly) or `errors.translate(...)`
        # / `some_module.translate(...)` (qualified) — the name must be
        # exactly "translate", the one entry point `errors.py` exposes.
        if isinstance(func, ast.Name):
            return func.id == "translate"
        if isinstance(func, ast.Attribute):
            return func.attr == "translate"
        return False
    # No `error=` keyword at all (e.g. positional-only, or omitted) is
    # itself a violation — every failed-job call must supply a translated
    # error, not rely on a default.
    return False


def test_every_mark_job_failed_call_site_is_discovered_and_non_empty() -> None:
    """structural-only: an AST walk over `src/` that reads source text
    and counts `mark_job_failed(...)` call sites, calling no product
    behaviour. The discovery mechanism itself must find at least one call
    site (this task's own two in `ingestion_runner.py`) — an empty result
    would make every assertion below vacuously true and silently stop
    checking anything, exactly the failure mode `_discovery.py`'s
    docstring warns about for "discovered from the source of truth"
    checks. Its behavioural counterpart is
    `tests/adapters/test_ingestion_runner.py`, which proves what
    `translate(...)` actually returns for each failure class — this file
    only proves every call site routes through it at all."""
    sites: list[tuple[Path, ast.Call]] = []
    for path in _iter_source_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for call in _mark_job_failed_calls(tree):
            sites.append((path, call))
    assert sites, "expected at least one mark_job_failed(...) call site under src/"


def test_every_mark_job_failed_call_site_routes_error_through_translate() -> None:
    """structural-only: same reason as
    `test_every_mark_job_failed_call_site_is_discovered_and_non_empty`
    above — an AST inspection of each discovered call site's `error=`
    keyword, calling no product behaviour."""
    violations: list[str] = []
    for path in _iter_source_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for call in _mark_job_failed_calls(tree):
            if not _error_keyword_is_a_translate_call(call):
                violations.append(f"{path.relative_to(_SRC_ROOT.parent.parent)}:{call.lineno}")
    assert not violations, (
        "every mark_job_failed(error=...) call site must pass a translate(...) call "
        f"(never str(exc) or a literal) — violations at: {violations}"
    )
