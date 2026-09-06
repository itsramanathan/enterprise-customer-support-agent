"""TASK-0013 endgame FIX 1 — the two e2e port invariants must both hold
regardless of whether `POSTGRES_PORT` happens to be exported in the shell
that runs pytest.

THE CLASS OF DEFECT (not the two instances). `api/config.py`'s `Settings`
is this repo's ONE authoritative resolver for the database endpoint —
process env, then repo-root `.env`, then the compose defaults, in that
order (see that module's docstring, and
`tests/invariants/test_database_resolver_parity.py` which holds the
TypeScript copy to the same constant). A second reader that resolves the
SAME setting by a different path is a silent fork of that contract. Two
such readers existed, and because they forked in OPPOSITE directions they
could not both be satisfied by any value of the ambient environment:

  * `test_e2e_environment_identity.py` read
    `os.environ.get("POSTGRES_PORT", "55432")` — a hardcoded literal
    default. In any checkout whose `.env` names a different port (a
    worktree on shifted ports, say), an UNEXPORTED `POSTGRES_PORT` sent
    the suite at a different database instance than the API under test,
    and the preflight correctly refused — the test failed for a reason
    that had nothing to do with the invariant it exists to prove.

  * `test_e2e_fixture_disposal.py::test_playwright_config_actually_applies_postgres_port_from_dotenv`
    writes a temp `.env` with `POSTGRES_PORT=1` and asserts the preflight
    fails NAMING port 1. Its subprocess inherited `os.environ` implicitly,
    and dotenv does not override an already-set variable — so an EXPORTED
    `POSTGRES_PORT` silently defeated the negative leg.

Export it and the second breaks; don't and the first breaks. This test is
the repro: one pytest invocation of both of those tests, run twice — once
with `POSTGRES_PORT` exported to the value `Settings` resolves, once with
it stripped from the environment entirely. Both cells must be green. A
fix that only moves the failure from one cell to the other is visible
here immediately.

SKIPPED-BLOCKING (never `@pytest.mark.skip`) when the inner run reports
its own SKIPPED-BLOCKING — the compose stack is not up, so neither leg
proved anything and neither did this. Same convention as
`tests/api/conftest.py._skip_blocking` and the two tests it drives.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from enterprise_support_agent.api.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]

INNER_NODE_IDS = (
    "tests/invariants/test_e2e_environment_identity.py::test_preflight_accepts_the_real_database_instance",
    "tests/invariants/test_e2e_fixture_disposal.py"
    "::test_playwright_config_actually_applies_postgres_port_from_dotenv",
)


def _inner_env(*, export_postgres_port: bool) -> dict[str, str]:
    """The ambient environment with `POSTGRES_PORT` deliberately controlled.

    Built by SUBTRACTION from `os.environ` rather than from scratch: the
    inner pytest still needs PATH (to find `npx`), HOME (npm/playwright
    caches) and the E2E_* handoff the gate exports. Only the one variable
    under test is controlled.
    """
    env = {k: v for k, v in os.environ.items() if k != "POSTGRES_PORT"}
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    if export_postgres_port:
        # The value the app itself would resolve — never a literal.
        env["POSTGRES_PORT"] = str(Settings().postgres_port)
    return env


@pytest.mark.parametrize("export_postgres_port", [False, True], ids=["unexported", "exported"])
def test_both_e2e_port_invariants_hold_whether_or_not_postgres_port_is_exported(
    export_postgres_port: bool,
) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", *INNER_NODE_IDS],
        cwd=REPO_ROOT,
        env=_inner_env(export_postgres_port=export_postgres_port),
        capture_output=True,
        text=True,
        timeout=900,
    )
    output = proc.stdout + proc.stderr

    if "SKIPPED-BLOCKING" in output:
        pytest.skip(
            "SKIPPED-BLOCKING: the inner run could not reach the compose stack, so neither "
            "port invariant proved anything and neither did this parity check — run "
            "`docker compose up -d --build` and retry. This is not a pass. Output tail:\n"
            f"{output[-1200:]}"
        )

    assert proc.returncode == 0, (
        "with POSTGRES_PORT "
        + ("exported to the value Settings resolves" if export_postgres_port else "absent from the environment")
        + ", one of the two e2e port invariants failed. They read the SAME setting, so they must "
        "resolve it by the SAME path (Settings / the repo-root .env) and must not depend on the "
        f"ambient shell. Inner run output tail:\n{output[-3000:]}"
    )
