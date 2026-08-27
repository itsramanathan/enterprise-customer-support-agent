"""Fix 05b §3 — every ACTIVE invariant's proof.path must be a real,
runnable test target for the runner run_proof will dispatch it to, not a
marker/config file whose only job used to be existing.

Fix 05 (docs/harness-fixes/05-proof-runner-outcomes.md) made
`tools.harness._proof_runner.run_proof` dispatch purely off the PATH: no
consumer reads `proof.command` to decide what actually executes any more.
Before fix 05, `proof.path` on a browser-kind invariant could legitimately
be a config file like `e2e/playwright.config.ts` — check.py's OLD dispatch
only used `path` for the existence check and ran the REAL suite via the
separately recorded `command: cd e2e && npx playwright test`. Under
run_proof, that same `path` is handed to Playwright as the target itself,
so a config file (which defines zero specs) always collects 0 — not a
runner bug, a proof-record/runner-contract mismatch fix 05 exposed.

INV-QA-0002 is the real, live instance: `proof.path: e2e/playwright.config.ts`.
This test is offline (no real pytest/vitest/playwright collection run) —
it only checks the SHAPE of the path against each runner's own naming
convention (or, for a directory, that it contains at least one file of that
shape), which is enough to catch "this path defines zero tests by
construction" without needing a live run.
"""
from __future__ import annotations

from pathlib import Path

from tools.harness._proof_runner import _proof_file, proof_kind_for
from tools.harness._store import DEFAULT_HARNESS_DIR, REPO_ROOT, load_invariants

_VITEST_FILE_SUFFIXES = (".test.ts", ".test.tsx")
_BROWSER_FILE_SUFFIXES = (".spec.ts", ".spec.tsx")


def _is_pytest_shaped_name(name: str) -> bool:
    return name.startswith("test_") and name.endswith(".py") or name.endswith("_test.py")


def _is_test_shaped(path: Path, kind: str) -> bool:
    """True if `path` is itself a file whose name matches the runner's own
    test-discovery convention, or a directory containing at least one such
    file (recursively) — the shape run_proof's require_narrow=False
    (check.py proof liveness) accepts as "a whole universal file/suite",
    not a marker that happens to sit next to the real tests."""
    if path.is_dir():
        if kind == "pytest":
            return any(path.rglob("test_*.py")) or any(path.rglob("*_test.py"))
        if kind == "vitest":
            return any(path.rglob(f"*{suffix}") for suffix in _VITEST_FILE_SUFFIXES)
        if kind == "browser":
            return any(path.rglob(f"*{suffix}") for suffix in _BROWSER_FILE_SUFFIXES)
        return False

    name = path.name
    if kind == "pytest":
        return _is_pytest_shaped_name(name)
    if kind == "vitest":
        return name.endswith(_VITEST_FILE_SUFFIXES)
    if kind == "browser":
        return name.endswith(_BROWSER_FILE_SUFFIXES)
    return False


def test_every_active_invariant_proof_path_is_test_shaped_for_its_runner() -> None:
    invariants = load_invariants(DEFAULT_HARNESS_DIR)
    violations: list[str] = []
    for inv in invariants:
        if inv.get("state") != "ACTIVE":
            continue
        proof = inv.get("proof") or {}
        raw_path = proof.get("path")
        if not raw_path:
            continue  # covered by check.py's dead_path check, not this one
        path = _proof_file(raw_path)
        full_path = REPO_ROOT / path
        if not full_path.exists():
            continue  # covered by check.py's dead_path check, not this one
        kind = proof_kind_for(raw_path)
        if not _is_test_shaped(full_path, kind):
            violations.append(
                f"{inv.get('id', '?')}: proof.path={raw_path!r} does not look like a {kind} "
                f"test target by naming convention — run_proof will collect 0 tests from it"
            )

    assert not violations, (
        "ACTIVE invariant(s) whose proof.path is not runnable as a test target under fix 05's "
        "path-driven run_proof dispatch:\n" + "\n".join(violations)
    )
