"""RED-first test for `KNOWLEDGE_INGESTION_FAILURE_INJECTION` (TASK-0004
c1-5, `api/config.py`'s module docstring): a dev/test-only seam, refused
outside `ENVIRONMENT=development|test` at `Settings` construction — same
fail-closed shape as `select_identity_provider`'s production refusal.
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.api.config import Environment, Settings


def test_defaults_to_false() -> None:
    assert Settings(session_secret="a" * 32).knowledge_ingestion_failure_injection is False


def test_allowed_in_development() -> None:
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.development,
        knowledge_ingestion_failure_injection=True,
    )
    assert settings.knowledge_ingestion_failure_injection is True


def test_allowed_in_test_environment() -> None:
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.test,
        knowledge_ingestion_failure_injection=True,
    )
    assert settings.knowledge_ingestion_failure_injection is True


def test_refused_in_staging() -> None:
    with pytest.raises(ValueError, match="failure_injection"):
        Settings(
            session_secret="a" * 32,
            environment=Environment.staging,
            knowledge_ingestion_failure_injection=True,
        )


def test_refused_in_production() -> None:
    with pytest.raises(ValueError, match="failure_injection"):
        Settings(
            session_secret="a" * 32,
            environment=Environment.production,
            knowledge_ingestion_failure_injection=True,
        )
