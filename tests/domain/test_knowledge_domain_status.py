"""RED-first unit tests for `derive_source_status` (`docs/specs/phase2-contracts.md`
§6): "Source.status is derived, never stored: disabled if disabled_at;
active if active_version_id; else failed if latest job failed; else staged
if a version exists; else empty."

Pure function, no I/O — covers all five states named in the contract, in
the precedence order the contract states (disabled beats everything else,
active beats failed/staged/empty, etc).
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from enterprise_support_agent.domain.knowledge import derive_source_status

_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)


def test_disabled_at_set_yields_disabled_regardless_of_other_fields() -> None:
    assert (
        derive_source_status(
            disabled_at=_NOW,
            active_version_id=uuid4(),
            latest_job_status="failed",
            has_version=True,
        )
        == "disabled"
    )


def test_active_version_id_set_yields_active() -> None:
    assert (
        derive_source_status(
            disabled_at=None,
            active_version_id=uuid4(),
            latest_job_status="failed",
            has_version=True,
        )
        == "active"
    )


def test_no_active_version_but_latest_job_failed_yields_failed() -> None:
    assert (
        derive_source_status(
            disabled_at=None,
            active_version_id=None,
            latest_job_status="failed",
            has_version=True,
        )
        == "failed"
    )


def test_no_active_version_no_failed_job_but_a_version_exists_yields_staged() -> None:
    assert (
        derive_source_status(
            disabled_at=None,
            active_version_id=None,
            latest_job_status=None,
            has_version=True,
        )
        == "staged"
    )
    assert (
        derive_source_status(
            disabled_at=None,
            active_version_id=None,
            latest_job_status="queued",
            has_version=True,
        )
        == "staged"
    )


def test_nothing_at_all_yields_empty() -> None:
    assert (
        derive_source_status(
            disabled_at=None,
            active_version_id=None,
            latest_job_status=None,
            has_version=False,
        )
        == "empty"
    )
