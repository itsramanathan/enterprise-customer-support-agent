"""The dev seed must refuse to run outside development, and must refuse
before ever touching a database connection. Offline: no network.

Run with `asyncio.run` rather than an async test function: the project
takes no dependency on a pytest-asyncio plugin for this one coroutine.
"""
from __future__ import annotations

import asyncio

import pytest

from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.seed import SeedRefusedError, run_seed


@pytest.mark.parametrize("environment", [Environment.test, Environment.staging, Environment.production])
def test_seed_refuses_outside_development(monkeypatch: pytest.MonkeyPatch, environment: Environment) -> None:
    def _fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("seed must not attempt a database connection when refused")

    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.connect", _fail_if_called)
    settings = Settings(environment=environment)

    with pytest.raises(SeedRefusedError):
        asyncio.run(run_seed(settings))
