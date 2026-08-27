"""Fix 08 §4 — the Python and TypeScript copies of the compose-Postgres
defaults cannot drift silently.

`enterprise_support_agent.api.config.COMPOSE_POSTGRES_DEFAULTS` is the ONE
Python-side constant `Settings` and `tools/harness/gate.py` render a DSN
from. `e2e/fixtures.ts` necessarily keeps its own TypeScript copy (a
different language cannot import the Python module) — this test parses that
TS file's literal default-DSN template and asserts it renders to exactly
the same string `render_compose_database_url` produces from the Python
constant, for the same port. A change to one side that is not mirrored on
the other fails here, structurally, rather than being discovered the next
time someone's `.env` has a non-default `POSTGRES_PORT`.

Static (regex over the TS source), not a Node subprocess: this repo's
Python test suite has no Node dependency otherwise, and the TS side is
three `const` declarations, not logic worth spinning up a JS interpreter to
evaluate.
"""
from __future__ import annotations

import re
from pathlib import Path

from enterprise_support_agent.api.config import COMPOSE_POSTGRES_DEFAULTS, render_compose_database_url

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_TS = REPO_ROOT / "e2e" / "fixtures.ts"

_DEFAULT_PORT_RE = re.compile(r'const POSTGRES_PORT = process\.env\.POSTGRES_PORT \?\? "(\d+)";')
_DEFAULT_DSN_RE = re.compile(
    r"const DEFAULT_DATABASE_URL = `postgresql://([^:]+):([^@]+)@([^:]+):\$\{POSTGRES_PORT\}/([^`]+)`;"
)


def _parse_ts_defaults() -> tuple[str, str, str, str, int]:
    text = FIXTURES_TS.read_text(encoding="utf-8")

    port_match = _DEFAULT_PORT_RE.search(text)
    assert port_match is not None, (
        f"could not find the POSTGRES_PORT default declaration in {FIXTURES_TS} — "
        "either it moved/was reworded, or this regex needs updating alongside it"
    )
    default_port = int(port_match.group(1))

    dsn_match = _DEFAULT_DSN_RE.search(text)
    assert dsn_match is not None, (
        f"could not find the DEFAULT_DATABASE_URL template in {FIXTURES_TS} — "
        "either it moved/was reworded, or this regex needs updating alongside it"
    )
    user, password, host, db = dsn_match.groups()
    return user, password, host, db, default_port


def test_e2e_fixtures_ts_still_declares_a_default_dsn_template() -> None:
    """Sanity: if the two regexes above ever stop matching (the TS file was
    refactored), fail here with a clear message rather than the parity
    assertion below passing vacuously on empty groups."""
    user, password, host, db, default_port = _parse_ts_defaults()
    assert user and password and host and db
    assert default_port > 0


def test_ts_default_dsn_template_matches_compose_postgres_defaults() -> None:
    user, password, host, db, default_port = _parse_ts_defaults()

    assert user == COMPOSE_POSTGRES_DEFAULTS["user"], (
        f"e2e/fixtures.ts's default DSN user {user!r} != COMPOSE_POSTGRES_DEFAULTS['user'] "
        f"{COMPOSE_POSTGRES_DEFAULTS['user']!r} — the two copies have drifted"
    )
    assert password == COMPOSE_POSTGRES_DEFAULTS["password"], (
        "e2e/fixtures.ts's default DSN password != COMPOSE_POSTGRES_DEFAULTS['password'] — "
        "the two copies have drifted"
    )
    assert host == COMPOSE_POSTGRES_DEFAULTS["host"], (
        f"e2e/fixtures.ts's default DSN host {host!r} != COMPOSE_POSTGRES_DEFAULTS['host'] "
        f"{COMPOSE_POSTGRES_DEFAULTS['host']!r} — the two copies have drifted"
    )
    assert db == COMPOSE_POSTGRES_DEFAULTS["db"], (
        f"e2e/fixtures.ts's default DSN db {db!r} != COMPOSE_POSTGRES_DEFAULTS['db'] "
        f"{COMPOSE_POSTGRES_DEFAULTS['db']!r} — the two copies have drifted"
    )

    ts_rendered = f"postgresql://{user}:{password}@{host}:{default_port}/{db}"
    py_rendered = render_compose_database_url(default_port)
    assert ts_rendered == py_rendered, (
        f"e2e/fixtures.ts's default DSN template renders to {ts_rendered!r} for POSTGRES_PORT="
        f"{default_port}, but render_compose_database_url({default_port}) gives {py_rendered!r} — "
        "the two copies have drifted"
    )
