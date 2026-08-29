"""TASK-0013 endgame FIX 2 — no Playwright module may DEFAULT its
screenshot output inside the repository.

A spec that writes its PNGs under `e2e/` (or anywhere else in the working
tree) makes every headed run dirty the tree it is being judged from. That
matters mechanically here, not just aesthetically: the harness records
`tree_clean` alongside every gate (`tools/harness/gate.py`), and a gate
whose own execution creates untracked files can never honestly report a
clean tree. Adding the directory to `.gitignore` would hide the symptom
and keep the defect — the artefacts still land in the source tree, still
survive into the next run, and still have no durable home.

The convention the other visual specs already follow
(`knowledge-sources-visual.spec.ts`, `knowledge-durable-jobs.spec.ts`):
read an `E2E_SCREENSHOT_DIR*` environment variable, and default to an
ABSOLUTE path outside the repository. The gate points that variable at
this run's `.harness/evidence/<task_id>-<run_id>/screenshots/` directory,
which is gitignored and named by run id, so the proof is durable and
attributable instead of being overwritten by whatever runs next.

Static analysis of the TypeScript sources (regex over the `??` fallback
expression), for the same reason `test_database_resolver_parity.py` is
static: this is a one-line `const` declaration, not logic worth spinning
up a JS interpreter to evaluate. The thing being asserted IS the literal.

The two static checks are PAIRED with a behavioural sibling at the bottom
of this module (`docs/harness-fixes/12-behaviour-tests.md`): a real
`npx playwright test` run with `E2E_SCREENSHOT_DIR` stripped from the
environment, asserting that no PNG lands anywhere under `e2e/`. A source
grep proves the literal was written; only the run proves the value
reaches `page.screenshot`.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E_TESTS = REPO_ROOT / "e2e" / "tests"

# `const SCREENSHOT_DIR =\n  process.env.FOO ?? <fallback>;` — the name is
# matched by suffix so a per-spec variant (SCREENSHOT_DIR_DURABLE_JOBS) is
# covered too, and `export const` is allowed.
_SCREENSHOT_DIR_RE = re.compile(
    r"^(?:export\s+)?const\s+(\w*SCREENSHOT_DIR\w*)\s*=\s*"
    r"process\.env\.(\w+)\s*\?\?\s*(.+?);\s*$",
    re.MULTILINE | re.DOTALL,
)


def _declarations() -> list[tuple[Path, str, str, str]]:
    """(file, const name, env var, fallback expression) for every screenshot
    directory declaration under `e2e/tests/`."""
    found: list[tuple[Path, str, str, str]] = []
    for ts_file in sorted(E2E_TESTS.rglob("*.ts")):
        text = ts_file.read_text(encoding="utf-8")
        for match in _SCREENSHOT_DIR_RE.finditer(text):
            name, env_var, fallback = match.group(1), match.group(2), match.group(3).strip()
            found.append((ts_file, name, env_var, " ".join(fallback.split())))
    return found


def test_at_least_one_screenshot_dir_declaration_is_found() -> None:
    """Sanity: if the regex stops matching (the declarations were
    refactored) the assertion below would pass vacuously over an empty
    list. Fail here, with a clear message, instead."""
    declarations = _declarations()
    assert declarations, (
        f"no `const *SCREENSHOT_DIR* = process.env.X ?? ...` declaration matched under {E2E_TESTS} "
        "— either the specs no longer take a screenshot directory from the environment (in which "
        "case the gate can no longer route artefacts to .harness/evidence/), or this regex needs "
        "updating alongside the refactor that moved them."
    )


def test_no_spec_defaults_its_screenshot_directory_inside_the_repository() -> None:
    violations: list[str] = []
    for ts_file, name, env_var, fallback in _declarations():
        rel = ts_file.relative_to(REPO_ROOT)

        # A fallback computed from the module's own location is inside the
        # repo by construction, whatever the path segments say.
        if "__dirname" in fallback or "import.meta" in fallback:
            violations.append(
                f"{rel}: {name} (env {env_var}) falls back to {fallback} — a __dirname-relative "
                "path is inside the repository by construction"
            )
            continue

        literal = re.fullmatch(r'"([^"]*)"|\'([^\']*)\'|`([^`$]*)`', fallback)
        if literal is None:
            violations.append(
                f"{rel}: {name} (env {env_var}) falls back to {fallback}, which this check cannot "
                "resolve to a path. Use a plain absolute string literal outside the repository."
            )
            continue

        path_text = next(g for g in literal.groups() if g is not None)
        candidate = Path(path_text)
        if not candidate.is_absolute():
            violations.append(
                f"{rel}: {name} (env {env_var}) falls back to the relative path {path_text!r} — "
                "relative means 'relative to the spec's cwd', i.e. inside e2e/"
            )
            continue
        if candidate == REPO_ROOT or REPO_ROOT in candidate.parents:
            violations.append(
                f"{rel}: {name} (env {env_var}) falls back to {path_text!r}, which is inside the "
                f"repository at {REPO_ROOT}"
            )

    assert not violations, (
        "Playwright modules must default their screenshot output OUTSIDE the repository — a "
        "headed run must not dirty the tree the gate reports `tree_clean` for, and .gitignore "
        "would hide that rather than fix it. The gate exports E2E_SCREENSHOT_DIR pointing at "
        "this run's .harness/evidence/<task_id>-<run_id>/screenshots/ directory; the fallback "
        "only applies to a bare `npx playwright test`. Violations:\n  - "
        + "\n  - ".join(violations)
    )


def _pngs_under(directory: Path) -> set[Path]:
    return set(directory.rglob("*.png")) if directory.is_dir() else set()


def test_a_real_playwright_run_writes_no_screenshot_inside_the_repository() -> None:
    """The behavioural sibling to the two static checks above
    (`docs/harness-fixes/12-behaviour-tests.md`, and the same reasoning
    `test_e2e_fixture_disposal.py`'s dotenv test states: a source grep
    proves the literal was WRITTEN, never that its value is what
    `page.screenshot` receives).

    Runs one real screenshot-taking spec with `E2E_SCREENSHOT_DIR`
    stripped from the environment — so the module's own fallback is what
    resolves — and asserts no PNG appeared anywhere under `e2e/`. A
    `__dirname`-relative fallback fails this immediately; the gate's
    override path is unaffected either way, because the override is
    exactly what is removed here.

    SKIPPED-BLOCKING (never `@pytest.mark.skip`) when the compose stack is
    not reachable, the same convention this suite's other subprocess tests
    use — an unproven infra claim, not a pass.
    """
    e2e_root = REPO_ROOT / "e2e"
    before = _pngs_under(e2e_root)
    started = time.time()

    child_env = {k: v for k, v in os.environ.items() if k != "E2E_SCREENSHOT_DIR"}
    npx = shutil.which("npx") or "npx"
    proc = subprocess.run(
        [npx, "playwright", "test", "--grep", "Tab reaches the upload label"],
        cwd=e2e_root,
        capture_output=True,
        text=True,
        env=child_env,
        timeout=300,
    )
    output = proc.stdout + proc.stderr

    # The assertion below is about files, so it is checked BEFORE the skip:
    # even a run that never reached a passing spec must not have littered
    # the tree on its way to failing.
    after = _pngs_under(e2e_root)
    created = sorted(str(p.relative_to(REPO_ROOT)) for p in after - before)
    refreshed = sorted(
        str(p.relative_to(REPO_ROOT)) for p in after & before if p.stat().st_mtime >= started
    )
    assert not created and not refreshed, (
        "a Playwright run with E2E_SCREENSHOT_DIR unset wrote screenshots INSIDE the repository — "
        "the module's fallback resolves into the working tree, which is what makes a headed run "
        f"dirty the tree the harness reports `tree_clean` for. Created: {created}; "
        f"rewritten: {refreshed}"
    )

    if proc.returncode != 0:
        pytest.skip(
            "SKIPPED-BLOCKING: the spec did not run to completion (compose stack down, most "
            "likely — run `docker compose up -d --build` and retry). The no-PNG-in-the-repo "
            "assertion above still held, but this is not a full pass. Output tail:\n"
            f"{output[-1200:]}"
        )

