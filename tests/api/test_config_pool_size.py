"""TASK-0004 follow-up (group (a) review): pool sizes are process
configuration, not literals baked into `api/` call sites — the same rule
`api/config.py`'s module docstring states for every other value the
process needs ("comes through `Settings`... never a string literal at
the call site", applied here to the pool-size integers instead of a
model id). `DATABASE_POOL_MIN_SIZE`/`DATABASE_POOL_MAX_SIZE` join
`Settings` with the same env-var-first, `.env`-second, declared-default-
third resolution every other field here uses (module docstring's
precedence order) — no separate resolver, matching `database_url`'s own
one-place-to-resolve rule."""
from __future__ import annotations

import pytest

from enterprise_support_agent.api.config import Settings


def test_default_pool_sizes_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_POOL_MIN_SIZE", raising=False)
    monkeypatch.delenv("DATABASE_POOL_MAX_SIZE", raising=False)

    settings = Settings(session_secret="a" * 32)

    assert settings.database_pool_min_size == 0
    assert settings.database_pool_max_size == 10


def test_env_vars_are_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_POOL_MIN_SIZE", "2")
    monkeypatch.setenv("DATABASE_POOL_MAX_SIZE", "3")

    settings = Settings(session_secret="a" * 32)

    assert settings.database_pool_min_size == 2
    assert settings.database_pool_max_size == 3


def test_refuses_non_positive_max_size() -> None:
    with pytest.raises(ValueError, match="database_pool_max_size"):
        Settings(session_secret="a" * 32, database_pool_max_size=0)

    with pytest.raises(ValueError, match="database_pool_max_size"):
        Settings(session_secret="a" * 32, database_pool_max_size=-1)


def test_refuses_negative_min_size() -> None:
    with pytest.raises(ValueError, match="database_pool_min_size"):
        Settings(session_secret="a" * 32, database_pool_min_size=-1)


def test_refuses_min_size_greater_than_max_size() -> None:
    with pytest.raises(ValueError, match="database_pool_min_size"):
        Settings(session_secret="a" * 32, database_pool_min_size=5, database_pool_max_size=3)
