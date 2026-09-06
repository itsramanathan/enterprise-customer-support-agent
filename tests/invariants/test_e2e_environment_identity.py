"""TASK-0006 (P2-033) — live proof that `e2e/global-setup.ts`'s preflight
refuses when the suite's own database instance differs from the API's,
even when the suite's target is perfectly REACHABLE and schema-shaped.

This is the reproduction named in `.harness/tasks/TASK-0006.analysis.yaml`
(`why.reproduction`): "e2e/tests/environment-identity.spec.ts::refuses to
run when the suite's database instance differs from the API's". It lives
here rather than as a `.spec.ts` because the thing under test IS the
preflight itself — a spec file cannot observe its own suite's preflight
refusing, since a refused preflight means no spec ever runs. Same
reasoning, same subprocess pattern, as
`test_e2e_fixture_disposal.py::test_playwright_config_actually_applies_postgres_port_from_dotenv`
(fix 12) — a real `npx playwright test` invocation, asserted on stdout.

The "reachable, schema-shaped, WRONG target" is a second DATABASE on the
SAME already-running compose Postgres server (`support_agent_e2e_decoy`,
created and dropped by this test) — not a second container. This is
deliberately the sharpest version of the P2-033 shape: `system_identifier`
(the server) is IDENTICAL between the real target and the decoy, so the
old reachability+table check could not distinguish them even in
principle; only `current_database()` differs, which is exactly why the
identity is hashed over BOTH (`api/database_identity.py`'s docstring).

SKIPPED-BLOCKING (never a hard failure, never `@pytest.mark.skip`) when
the compose Postgres or the API is unreachable — same convention
`tests/api/conftest.py._skip_blocking` and fix 12's test above use.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import uuid

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings

# The port is resolved through `Settings` — the SAME single authoritative
# path the application itself uses (process env, then repo-root `.env`, then
# the compose defaults; see api/config.py's docstring and
# tests/invariants/test_database_resolver_parity.py). Never a literal
# default: a hardcoded fallback here is a second resolver for a setting that
# is contracted to have exactly one, and it silently pointed this suite at a
# different database instance than the API under test in any checkout whose
# `.env` names another port (TASK-0013 endgame FIX 1;
# tests/invariants/test_postgres_port_resolution_parity.py is the repro).
REAL_PORT = str(Settings().postgres_port)


def _skip_blocking(reason: str) -> None:
    pytest.skip(f"SKIPPED-BLOCKING: {reason} — this is not a pass, it is an unproven infra claim.")


def _run_login_spec(env_overrides: dict[str, str]) -> tuple[int, str]:
    e2e_root = __import__("pathlib").Path(__file__).resolve().parents[2] / "e2e"
    npx = shutil.which("npx") or "npx"
    env = {**os.environ, **env_overrides}
    proc = subprocess.run(
        [npx, "playwright", "test", "--grep", "unauthenticated /agents redirects"],
        cwd=e2e_root,
        capture_output=True,
        text=True,
        env=env,
        timeout=90,
    )
    return proc.returncode, proc.stdout + proc.stderr


def test_preflight_refuses_a_reachable_schema_shaped_wrong_database_instance() -> None:
    settings = Settings()
    admin_dsn = settings.database_url
    assert admin_dsn is not None
    decoy_db = f"e2e_decoy_{uuid.uuid4().hex[:8]}"

    async def _create_decoy() -> str:
        conn = await asyncpg.connect(admin_dsn, timeout=5)
        try:
            await conn.execute(f'CREATE DATABASE "{decoy_db}"')
        finally:
            await conn.close()

        decoy_dsn = admin_dsn.rsplit("/", 1)[0] + f"/{decoy_db}"
        decoy_conn = await asyncpg.connect(decoy_dsn, timeout=5)
        try:
            await decoy_conn.execute(
                "CREATE TABLE agents (id uuid primary key, name text, created_at timestamptz default now())"
            )
        finally:
            await decoy_conn.close()
        return decoy_dsn

    async def _drop_decoy() -> None:
        conn = await asyncpg.connect(admin_dsn, timeout=5)
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{decoy_db}" WITH (FORCE)')
        finally:
            await conn.close()

    import asyncio

    try:
        decoy_dsn = asyncio.run(_create_decoy())
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
        _skip_blocking(f"compose Postgres unavailable at {settings.database_fingerprint} ({exc})")
        return  # pragma: no cover

    try:
        returncode, output = _run_login_spec({"E2E_DATABASE_URL": decoy_dsn, "POSTGRES_PORT": REAL_PORT})
    finally:
        asyncio.run(_drop_decoy())

    if "e2e preflight: could not reach" in output and "GET" not in output:
        # The API itself (not just Postgres) must be reachable for this
        # test to prove anything about IDENTITY refusal specifically.
        _skip_blocking(f"the API under test at http://localhost:8000 was unreachable. Output tail:\n{output[-800:]}")
        return  # pragma: no cover

    assert returncode != 0, (
        f"a reachable decoy database (same server, different database) should have been REFUSED "
        f"by the identity check, not allowed to run. Output tail:\n{output[-1200:]}"
    )
    assert "REFUSED" in output and "does not match the API's" in output, (
        f"the preflight failed, but not with the expected identity-mismatch refusal — a different "
        f"(possibly pre-existing) failure may have masked the claim this test proves. Output tail:\n"
        f"{output[-1200:]}"
    )


def test_preflight_accepts_the_real_database_instance() -> None:
    """Positive leg: the real, correctly-resolved DSN must pass the
    identity check and print the match line — proof this isn't refusing
    everything indiscriminately."""
    returncode, output = _run_login_spec({"POSTGRES_PORT": REAL_PORT})

    if "e2e preflight: cannot reach" in output or "could not reach" in output:
        _skip_blocking(f"compose Postgres/API unreachable at localhost:{REAL_PORT}. Output tail:\n{output[-800:]}")
        return  # pragma: no cover

    assert "database identity" in output and "matches the API's" in output, (
        f"the real database instance was not accepted by the identity check. Output tail:\n{output[-1200:]}"
    )
    assert returncode == 0, f"the real database instance should let the spec run. Output tail:\n{output[-1200:]}"
