"""IdentityProvider port + seeded dev implementation (spec §2). The seeded
stub must never be reachable in production — `create_app` refuses to start
rather than silently authenticating against fake users. Offline: no
network, no database."""
from __future__ import annotations

import uuid

import pytest

from enterprise_support_agent.adapters.platform.identity import SeededIdentityProvider
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.main import create_app

SEEDED_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")


def test_seeded_provider_authenticates_a_known_seeded_email() -> None:
    provider = SeededIdentityProvider(
        seeded_users={"a@acme.com": SEEDED_USER_ID},
    )

    record = provider.authenticate(email="a@acme.com", secret=None)

    assert record is not None
    assert record.id == SEEDED_USER_ID
    assert record.email == "a@acme.com"


def test_seeded_provider_returns_none_for_an_unknown_email() -> None:
    provider = SeededIdentityProvider(seeded_users={"a@acme.com": SEEDED_USER_ID})

    assert provider.authenticate(email="nobody@acme.com", secret=None) is None


def test_create_app_refuses_to_start_in_production_with_the_seeded_stub() -> None:
    # TASK-0010 group (c): a production Settings must also select
    # knowledge_job_execution="worker" — "inline" is refused outside
    # development|test at construction (api/config.py), independent of
    # this test's own identity-provider claim.
    # TASK-0012 (§13.5/§13.7): same reasoning for
    # knowledge_malware_scanner — "none" (the default) is refused
    # outside development|test unless the unavailable policy is "skip".
    settings = Settings(
        environment=Environment.production,
        session_secret="a" * 32,
        knowledge_job_execution="worker",
        knowledge_malware_scanner="clamd",
    )

    with pytest.raises(RuntimeError):
        create_app(settings)


def test_create_app_starts_fine_in_development_with_the_seeded_stub() -> None:
    settings = Settings(environment=Environment.development, session_secret="a" * 32)

    create_app(settings)  # should not raise
