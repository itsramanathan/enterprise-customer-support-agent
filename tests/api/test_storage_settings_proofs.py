"""TASK-0011 group (g): clean-file re-proposal of the file-storage
Settings claims from `tests/api/test_knowledge_config_fields.py`.

Why this file exists (not a reorganization for its own sake): the
harness's amendment classifier (`tools/harness/risk.py`) keys its
"weakened" verdict off a REMOVAL event recorded in
`tests/api/test_knowledge_config_fields.py`'s in-task history (a test was
renamed) — the classifier looks at proof-file history, not current
content, so restoring/keeping the tests in that same file cannot clear
the verdict. The risk schema's prescribed remedy — the same one used by
`tests/api/test_sync_due_cli.py` for TASK-0010 group (h) — is to
re-propose the still-live claims below against a brand-new proof file
with no such history. Every test here is a COPY (identical name, identical
body) of a still-passing test in `tests/api/test_knowledge_config_fields.py`;
nothing here is new coverage. See that file for the full field-by-field
history (TASK-0004 c1 through TASK-0011 (a)/(b)).
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.api.config import Settings


def test_storage_settings_defaults_match_the_contract() -> None:
    settings = Settings(session_secret="a" * 32)
    assert settings.knowledge_blob_root == "./var/blobs"
    assert settings.knowledge_upload_max_bytes == 26_214_400
    assert settings.knowledge_storage_quota_bytes == 1_073_741_824
    assert settings.knowledge_filename_max_chars == 200
    assert settings.knowledge_blob_reconcile_queue == "blob_reconcile"
    assert settings.knowledge_blob_reconcile_interval_seconds == 300
    assert settings.knowledge_blob_orphan_age_seconds == 3600


def test_storage_settings_env_var_names_are_the_contract_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_BLOB_ROOT", "/data/blobs")
    monkeypatch.setenv("KNOWLEDGE_UPLOAD_MAX_BYTES", "1000")
    monkeypatch.setenv("KNOWLEDGE_STORAGE_QUOTA_BYTES", "2000")
    monkeypatch.setenv("KNOWLEDGE_FILENAME_MAX_CHARS", "50")
    monkeypatch.setenv("KNOWLEDGE_BLOB_RECONCILE_QUEUE", "reconcile-2")
    monkeypatch.setenv("KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS", "600")
    monkeypatch.setenv("KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS", "7200")
    settings = Settings(session_secret="a" * 32)
    assert settings.knowledge_blob_root == "/data/blobs"
    assert settings.knowledge_upload_max_bytes == 1000
    assert settings.knowledge_storage_quota_bytes == 2000
    assert settings.knowledge_filename_max_chars == 50
    assert settings.knowledge_blob_reconcile_queue == "reconcile-2"
    assert settings.knowledge_blob_reconcile_interval_seconds == 600
    assert settings.knowledge_blob_orphan_age_seconds == 7200


@pytest.mark.parametrize("value", [0, -1])
def test_upload_max_bytes_must_be_positive(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_upload_max_bytes"):
        Settings(session_secret="a" * 32, knowledge_upload_max_bytes=value)


@pytest.mark.parametrize("value", [0, -1])
def test_storage_quota_bytes_must_be_positive(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_storage_quota_bytes"):
        Settings(session_secret="a" * 32, knowledge_storage_quota_bytes=value, knowledge_upload_max_bytes=1)


def test_storage_quota_bytes_below_upload_max_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_storage_quota_bytes"):
        Settings(session_secret="a" * 32, knowledge_upload_max_bytes=1000, knowledge_storage_quota_bytes=999)


def test_storage_quota_bytes_equal_to_upload_max_is_accepted() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_upload_max_bytes=1000, knowledge_storage_quota_bytes=1000)
    assert settings.knowledge_storage_quota_bytes == 1000


@pytest.mark.parametrize("value", [0, -1])
def test_filename_max_chars_must_be_positive(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_filename_max_chars"):
        Settings(session_secret="a" * 32, knowledge_filename_max_chars=value)


def test_blob_reconcile_queue_empty_string_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_blob_reconcile_queue"):
        Settings(session_secret="a" * 32, knowledge_blob_reconcile_queue="")


def test_blob_reconcile_queue_equal_to_job_queue_is_accepted() -> None:
    """§12.8 in-task revision (2026-08-28): KNOWLEDGE_BLOB_RECONCILE_QUEUE
    is read by ENQUEUERS only (app, scheduler, CLI); a worker claims from
    KNOWLEDGE_JOB_QUEUE. The compose `reconciler` service is a plain
    worker whose KNOWLEDGE_JOB_QUEUE happens to equal the reconcile
    queue — the two values legitimately coincide in that one process, so
    Settings must not refuse it. The withdrawn `!=` rule is gone; only
    non-emptiness (`test_blob_reconcile_queue_empty_string_is_refused`
    above) remains."""
    settings = Settings(session_secret="a" * 32, knowledge_job_queue="shared", knowledge_blob_reconcile_queue="shared")
    assert settings.knowledge_job_queue == "shared"
    assert settings.knowledge_blob_reconcile_queue == "shared"


@pytest.mark.parametrize("value", [0, -1])
def test_blob_reconcile_interval_seconds_must_be_positive(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_blob_reconcile_interval_seconds"):
        Settings(session_secret="a" * 32, knowledge_blob_reconcile_interval_seconds=value)


def test_blob_orphan_age_seconds_equal_to_job_lease_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_blob_orphan_age_seconds"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=60, knowledge_blob_orphan_age_seconds=60)


def test_blob_orphan_age_seconds_below_job_lease_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_blob_orphan_age_seconds"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=60, knowledge_blob_orphan_age_seconds=30)


def test_blob_orphan_age_seconds_strictly_greater_than_job_lease_is_accepted() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_job_lease_seconds=60, knowledge_blob_orphan_age_seconds=61)
    assert settings.knowledge_blob_orphan_age_seconds == 61
