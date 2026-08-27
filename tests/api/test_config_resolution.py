"""Fix 08: `Settings` is the ONE place the database endpoint is resolved.

Before this fix there were three resolvers (`api/config.py`'s `Settings`,
`tools/harness/gate.py`'s `_compose_database_url`, `e2e/fixtures.ts`'s
`databaseUrl`), two of them wrong on a machine whose `.env` carries a
non-default `POSTGRES_PORT` (see docs/harness-fixes/08-config-resolver.md).
This file pins the ONE precedence order `Settings` now owns:

  1. explicit constructor argument
  2. process environment
  3. repo-root `.env` (resolved from `__file__`, not CWD)
  4. compose defaults (`COMPOSE_POSTGRES_DEFAULTS`) with `POSTGRES_PORT` applied

`tools/harness/test_gate_uses_settings.py` covers gate.py importing this
instead of maintaining a second copy; `tests/invariants/
test_database_resolver_parity.py` covers the e2e side agreeing with
`COMPOSE_POSTGRES_DEFAULTS`.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic_settings import SettingsConfigDict

from enterprise_support_agent.api.config import (
    COMPOSE_POSTGRES_DEFAULTS,
    ENV_FILE,
    REPO_ROOT,
    Settings,
    render_compose_database_url,
)


def _settings_with_env_file(env_file: Path) -> type[Settings]:
    """A `Settings` subclass pointed at a throwaway `.env`, so precedence
    tests can control level 3 without touching this repo's real `.env` or
    depending on what happens to be in it."""

    class _IsolatedSettings(Settings):
        model_config = SettingsConfigDict(env_file=str(env_file), extra="ignore")

    return _IsolatedSettings


def test_constructor_argument_wins_over_everything(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://a:b@dotenv-host:1111/dotenv-db\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://a:b@env-host:2222/env-db")

    settings_cls = _settings_with_env_file(env_file)
    settings = settings_cls(database_url="postgresql://a:b@ctor-host:3333/ctor-db", session_secret="a" * 32)

    assert settings.database_url == "postgresql://a:b@ctor-host:3333/ctor-db"


def test_process_environment_wins_over_dotenv(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://a:b@dotenv-host:1111/dotenv-db\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://a:b@env-host:2222/env-db")

    settings_cls = _settings_with_env_file(env_file)
    settings = settings_cls(session_secret="a" * 32)

    assert settings.database_url == "postgresql://a:b@env-host:2222/env-db"


def test_dotenv_wins_over_compose_defaults(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://a:b@dotenv-host:1111/dotenv-db\n", encoding="utf-8")

    settings_cls = _settings_with_env_file(env_file)
    settings = settings_cls(session_secret="a" * 32)

    assert settings.database_url == "postgresql://a:b@dotenv-host:1111/dotenv-db"


def test_postgres_port_in_dotenv_alone_yields_a_dsn_on_that_port(tmp_path, monkeypatch) -> None:
    """The exact D5-shaped bug this fix closes: a `.env` carrying
    `POSTGRES_PORT=55432` and nothing else must produce a DSN on 55432, with
    no `DATABASE_URL` exported by hand."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("POSTGRES_PORT=55432\n", encoding="utf-8")

    settings_cls = _settings_with_env_file(env_file)
    settings = settings_cls(session_secret="a" * 32)

    assert settings.database_url == render_compose_database_url(55432)
    assert ":55432/" in settings.database_url


def test_no_dotenv_no_env_falls_back_to_compose_defaults_on_5432(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    env_file = tmp_path / ".env"  # deliberately does not exist

    settings_cls = _settings_with_env_file(env_file)
    settings = settings_cls(session_secret="a" * 32)

    assert settings.database_url == render_compose_database_url(5432)
    assert settings.database_url == (
        f"postgresql://{COMPOSE_POSTGRES_DEFAULTS['user']}:{COMPOSE_POSTGRES_DEFAULTS['password']}"
        f"@{COMPOSE_POSTGRES_DEFAULTS['host']}:5432/{COMPOSE_POSTGRES_DEFAULTS['db']}"
    )


def test_env_file_resolves_from_repo_root_regardless_of_cwd(monkeypatch, tmp_path) -> None:
    """`env_file` is an absolute path computed from this module's own
    `__file__`, not the process CWD — so `pytest` run from any directory
    sees the same repo-root `.env` docker-compose.yml and
    e2e/playwright.config.ts read.

    Constructs the REAL `Settings` (not the isolated subclass) precisely to
    prove it reads THIS repo's actual `.env`, from a CWD that is nowhere
    near it."""
    if not ENV_FILE.exists():
        pytest.skip("no repo-root .env on this machine; nothing to prove CWD-independence against")

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.chdir(tmp_path)

    settings = Settings(session_secret="a" * 32)

    expected_port = None
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("POSTGRES_PORT="):
            expected_port = line.split("=", 1)[1].strip()
    if expected_port is None:
        pytest.skip("repo-root .env declares no POSTGRES_PORT")

    assert settings.database_url is not None  # Settings() always resolves one; narrows str | None
    assert f":{expected_port}/" in settings.database_url, (
        f"Settings() from CWD={tmp_path} resolved {settings.database_url!r}, not honoring "
        f"POSTGRES_PORT={expected_port} from {ENV_FILE} — env_file must be absolute, computed "
        "from __file__, not relative to CWD."
    )


def test_database_fingerprint_excludes_the_password() -> None:
    settings = Settings(
        database_url="postgresql://support_agent:super-secret-password@localhost:5432/support_agent",
        session_secret="a" * 32,
    )

    fingerprint = settings.database_fingerprint

    assert "super-secret-password" not in fingerprint
    assert "support_agent" not in fingerprint.split("#")[0].split(":")[0]  # not in the host segment
    assert fingerprint.startswith("localhost:5432/support_agent#")
    # host:port/dbname + '#' + 8 hex chars, nothing else
    digest = fingerprint.rsplit("#", 1)[1]
    assert len(digest) == 8
    int(digest, 16)  # raises ValueError if not hex


def test_database_fingerprint_changes_when_the_dsn_changes() -> None:
    a = Settings(database_url="postgresql://u:p@host-a:5432/db", session_secret="a" * 32)
    b = Settings(database_url="postgresql://u:p@host-b:5432/db", session_secret="a" * 32)

    assert a.database_fingerprint != b.database_fingerprint


def test_render_compose_database_url_matches_compose_postgres_defaults() -> None:
    dsn = render_compose_database_url(9999)
    d = COMPOSE_POSTGRES_DEFAULTS
    assert dsn == f"postgresql://{d['user']}:{d['password']}@{d['host']}:9999/{d['db']}"


def test_repo_root_is_the_actual_repository_root() -> None:
    """Sanity check on the parents[3] arithmetic in config.py: if the file
    ever moves, this fails loudly instead of silently resolving `.env` to
    the wrong directory."""
    assert (REPO_ROOT / "docker-compose.yml").exists()
    assert (REPO_ROOT / ".harness").is_dir()
