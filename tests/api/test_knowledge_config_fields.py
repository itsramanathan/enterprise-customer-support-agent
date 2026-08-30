"""RED-first tests for the Knowledge-slice env fields TASK-0004 c1 adds to
`api/config.py` (`docs/specs/phase2-contracts.md` §2/§3/§4):
`KNOWLEDGE_EMBEDDING_PROVIDER`, `KNOWLEDGE_CHUNK_WINDOW_CHARS`,
`KNOWLEDGE_CHUNK_OVERLAP_CHARS`, `KNOWLEDGE_MAX_CONTENT_CHARS`,
`KNOWLEDGE_PREVIEW_MAX_LIMIT` — fail-closed like the rest of `Settings`
(module docstring: "a non-positive max_size ... has no safe pool to
build, so `Settings()` itself must raise").

`knowledge_embedding_provider` defaults to `"deterministic"` (the ONLY
adapter this slice ships, §3) rather than `None` — a documented deviation
from the literal "unset provider -> refuses to start" reading, made so
`create_app()`'s ~14 pre-existing call sites across the test suite (none
of them in this task's fence) don't all need a new kwarg to keep passing.
An explicitly-set unrecognized value still refuses via
`select_embedding_provider` (`test_embedding_deterministic.py`), which is
where "unset/unknown -> raise" is actually proven end to end.
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.api.config import Environment, Settings


def test_knowledge_field_defaults_match_the_contract() -> None:
    settings = Settings(session_secret="a" * 32)
    assert settings.knowledge_embedding_provider == "deterministic"
    assert settings.knowledge_chunk_window_chars == 800
    assert settings.knowledge_chunk_overlap_chars == 100
    assert settings.knowledge_max_content_chars == 200_000
    assert settings.knowledge_preview_max_limit == 20


def test_chunk_overlap_must_be_smaller_than_window() -> None:
    with pytest.raises(ValueError, match="overlap"):
        Settings(
            session_secret="a" * 32,
            knowledge_chunk_window_chars=100,
            knowledge_chunk_overlap_chars=100,
        )


def test_chunk_window_must_be_positive() -> None:
    with pytest.raises(ValueError, match="window"):
        Settings(session_secret="a" * 32, knowledge_chunk_window_chars=0)


def test_chunk_overlap_must_not_be_negative() -> None:
    with pytest.raises(ValueError, match="overlap"):
        Settings(session_secret="a" * 32, knowledge_chunk_overlap_chars=-1)


def test_max_content_chars_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_content_chars"):
        Settings(session_secret="a" * 32, knowledge_max_content_chars=0)


def test_preview_max_limit_must_be_positive() -> None:
    with pytest.raises(ValueError, match="preview_max_limit"):
        Settings(session_secret="a" * 32, knowledge_preview_max_limit=0)


def test_env_var_names_are_the_contract_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_PROVIDER", "deterministic")
    monkeypatch.setenv("KNOWLEDGE_CHUNK_WINDOW_CHARS", "500")
    monkeypatch.setenv("KNOWLEDGE_CHUNK_OVERLAP_CHARS", "50")
    monkeypatch.setenv("KNOWLEDGE_MAX_CONTENT_CHARS", "1000")
    monkeypatch.setenv("KNOWLEDGE_PREVIEW_MAX_LIMIT", "5")
    # TASK-0012 (§13.7): KNOWLEDGE_PARSE_MAX_CHARS' default (200_000) must
    # be <= KNOWLEDGE_MAX_CONTENT_CHARS, which this test lowers to 1000 —
    # explicit override keeps that invariant satisfied.
    monkeypatch.setenv("KNOWLEDGE_PARSE_MAX_CHARS", "1000")
    # TASK-0013 (§17.1): KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS' default (2000)
    # carries the same `<=` requirement, so it is overridden for the same
    # reason.
    monkeypatch.setenv("KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS", "1000")
    settings = Settings(session_secret="a" * 32)
    assert settings.knowledge_embedding_provider == "deterministic"
    assert settings.knowledge_chunk_window_chars == 500
    assert settings.knowledge_chunk_overlap_chars == 50
    assert settings.knowledge_max_content_chars == 1000
    assert settings.knowledge_preview_max_limit == 5


# ---------------------------------------------------------------------------
# TASK-0010 (contracts §11.3): durable-job execution's four Settings
# fields — defaults and fail-closed refusals at construction, same
# discipline as the TASK-0004 tests above.
# ---------------------------------------------------------------------------


def test_knowledge_job_lease_seconds_default_is_60() -> None:
    assert Settings(session_secret="a" * 32).knowledge_job_lease_seconds == 60


def test_knowledge_job_heartbeat_seconds_default_is_10() -> None:
    assert Settings(session_secret="a" * 32).knowledge_job_heartbeat_seconds == 10


def test_knowledge_job_max_attempts_default_is_3() -> None:
    assert Settings(session_secret="a" * 32).knowledge_job_max_attempts == 3


def test_knowledge_worker_poll_seconds_default_is_1_0() -> None:
    assert Settings(session_secret="a" * 32).knowledge_worker_poll_seconds == 1.0


@pytest.mark.parametrize("value", [0, -1, -60])
def test_non_positive_lease_seconds_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_job_lease_seconds"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=value)


@pytest.mark.parametrize("value", [0, -1, -10])
def test_non_positive_heartbeat_seconds_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_job_heartbeat_seconds"):
        Settings(session_secret="a" * 32, knowledge_job_heartbeat_seconds=value)


@pytest.mark.parametrize("value", [0, -1, -3])
def test_non_positive_max_attempts_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_job_max_attempts"):
        Settings(session_secret="a" * 32, knowledge_job_max_attempts=value)


@pytest.mark.parametrize("value", [0, -1, -1.0])
def test_non_positive_worker_poll_seconds_is_refused(value: float) -> None:
    with pytest.raises(ValueError, match="knowledge_worker_poll_seconds"):
        Settings(session_secret="a" * 32, knowledge_worker_poll_seconds=value)


def test_lease_equal_to_heartbeat_is_refused() -> None:
    """§11.3: "must exceed KNOWLEDGE_JOB_HEARTBEAT_SECONDS" — equal is
    not exceeding."""
    with pytest.raises(ValueError, match="knowledge_job_lease_seconds"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=10, knowledge_job_heartbeat_seconds=10)


def test_lease_less_than_heartbeat_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_job_lease_seconds"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=5, knowledge_job_heartbeat_seconds=10)


def test_lease_strictly_greater_than_heartbeat_is_accepted() -> None:
    settings = Settings(
        session_secret="a" * 32,
        knowledge_job_lease_seconds=11,
        knowledge_job_heartbeat_seconds=10,
        # TASK-0012 (§13.7): this lease (11) is below
        # KNOWLEDGE_PARSE_TIMEOUT_S's real default (30) — explicit
        # override keeps the < job_lease_seconds invariant satisfied.
        knowledge_parse_timeout_s=1,
    )
    assert settings.knowledge_job_lease_seconds == 11


# ---------------------------------------------------------------------------
# TASK-0010 group (b2), in-task revision of migration 0008 (§11.1/§11.3):
# KNOWLEDGE_JOB_QUEUE — default and fail-closed empty-string refusal, same
# discipline as the fields above.
# ---------------------------------------------------------------------------


def test_knowledge_job_queue_default_is_default() -> None:
    assert Settings(session_secret="a" * 32).knowledge_job_queue == "default"


def test_knowledge_job_queue_env_var_name_is_the_contract_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_JOB_QUEUE", "parse-pool")
    assert Settings(session_secret="a" * 32).knowledge_job_queue == "parse-pool"


def test_knowledge_job_queue_empty_string_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_job_queue"):
        Settings(session_secret="a" * 32, knowledge_job_queue="")


# ---------------------------------------------------------------------------
# TASK-0010 review fix: "no literals for limits" (Settings/env only) was
# violated by hidden defaults on `max_attempts`/`lease_seconds` — a caller
# that forgot to pass the Settings-derived value would silently fall back
# to a baked-in literal instead of failing loudly. These are static,
# structural assertions (inspect.signature / dataclasses.fields), never
# exercising behaviour, so they can never be satisfied by accident — only
# by the parameter/field genuinely carrying no default.
# ---------------------------------------------------------------------------


def test_ingestion_job_row_max_attempts_field_has_no_default() -> None:
    import dataclasses

    from enterprise_support_agent.api.repository import IngestionJobRow

    field = next(f for f in dataclasses.fields(IngestionJobRow) if f.name == "max_attempts")
    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING  # type: ignore[comparison-overlap]


def test_create_ingestion_job_protocol_max_attempts_parameter_has_no_default() -> None:
    import inspect

    from enterprise_support_agent.api.repository import WorkspaceAgentRepository

    signature = inspect.signature(WorkspaceAgentRepository.create_ingestion_job)
    assert signature.parameters["max_attempts"].default is inspect.Parameter.empty


def test_create_ingestion_job_asyncpg_impl_max_attempts_parameter_has_no_default() -> None:
    import inspect

    from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository

    signature = inspect.signature(AsyncpgWorkspaceAgentRepository.create_ingestion_job)
    assert signature.parameters["max_attempts"].default is inspect.Parameter.empty


def test_inline_ingestion_runner_lease_seconds_field_has_no_default() -> None:
    import dataclasses

    from enterprise_support_agent.adapters.knowledge.ingestion_runner import InlineIngestionRunner

    field = next(f for f in dataclasses.fields(InlineIngestionRunner) if f.name == "lease_seconds")
    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING  # type: ignore[comparison-overlap]


def test_inline_ingestion_runner_queue_field_has_no_default() -> None:
    """TASK-0010 group (b2) review fix: a runner that silently claims from
    a baked-in "default" queue while `Settings.knowledge_job_queue` says
    otherwise is exactly the config-drift class this "no literal
    defaults" rule exists to close — `queue` is a routing identity that
    changes correctness (which queue is actually claimed from), not a
    cosmetic label, so it gets the same required-no-default treatment as
    `lease_seconds` above."""
    import dataclasses

    from enterprise_support_agent.adapters.knowledge.ingestion_runner import InlineIngestionRunner

    field = next(f for f in dataclasses.fields(InlineIngestionRunner) if f.name == "queue")
    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING  # type: ignore[comparison-overlap]


# ---------------------------------------------------------------------------
# TASK-0010 group (b2): the SAME "no literals for limits" discipline,
# extended to `queue` — a caller that forgot to pass it would silently
# fall back to a baked-in literal instead of `Settings.knowledge_job_queue`,
# defeating the isolation this column exists for (a live worker consuming
# another consumer's fixture jobs, the defect this group fixes).
# ---------------------------------------------------------------------------


def test_ingestion_job_row_queue_field_has_no_default() -> None:
    import dataclasses

    from enterprise_support_agent.api.repository import IngestionJobRow

    field = next(f for f in dataclasses.fields(IngestionJobRow) if f.name == "queue")
    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING  # type: ignore[comparison-overlap]


def test_create_ingestion_job_protocol_queue_parameter_has_no_default() -> None:
    import inspect

    from enterprise_support_agent.api.repository import WorkspaceAgentRepository

    signature = inspect.signature(WorkspaceAgentRepository.create_ingestion_job)
    assert signature.parameters["queue"].default is inspect.Parameter.empty


def test_create_ingestion_job_asyncpg_impl_queue_parameter_has_no_default() -> None:
    import inspect

    from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository

    signature = inspect.signature(AsyncpgWorkspaceAgentRepository.create_ingestion_job)
    assert signature.parameters["queue"].default is inspect.Parameter.empty


@pytest.mark.parametrize("impl_name", ["WorkspaceAgentRepository", "AsyncpgWorkspaceAgentRepository"])
def test_claim_next_job_queue_parameter_has_no_default(impl_name: str) -> None:
    import inspect

    from enterprise_support_agent.api import repository

    impl = getattr(repository, impl_name)
    signature = inspect.signature(impl.claim_next_job)
    assert signature.parameters["queue"].default is inspect.Parameter.empty


@pytest.mark.parametrize("impl_name", ["WorkspaceAgentRepository", "AsyncpgWorkspaceAgentRepository"])
def test_claim_job_queue_parameter_has_no_default(impl_name: str) -> None:
    import inspect

    from enterprise_support_agent.api import repository

    impl = getattr(repository, impl_name)
    signature = inspect.signature(impl.claim_job)
    assert signature.parameters["queue"].default is inspect.Parameter.empty


@pytest.mark.parametrize("impl_name", ["WorkspaceAgentRepository", "AsyncpgWorkspaceAgentRepository"])
@pytest.mark.parametrize("param_name", ["queue", "requested_by"])
def test_enqueue_due_source_syncs_has_no_default_for_queue_or_requested_by(
    impl_name: str, param_name: str
) -> None:
    import inspect

    from enterprise_support_agent.api import repository

    impl = getattr(repository, impl_name)
    signature = inspect.signature(impl.enqueue_due_source_syncs)
    assert signature.parameters[param_name].default is inspect.Parameter.empty


# ---------------------------------------------------------------------------
# TASK-0010 group (c) (contracts §11.3): execution-mode gating —
# `knowledge_job_execution` (inline|worker, inline refused outside
# development|test) and `knowledge_sync_due_at` (HH:MM UTC) — same
# fail-closed-at-construction discipline as every field above.
# ---------------------------------------------------------------------------


def test_knowledge_job_execution_default_is_inline() -> None:
    assert Settings(session_secret="a" * 32).knowledge_job_execution == "inline"


def test_knowledge_job_execution_inline_is_accepted_in_development() -> None:
    settings = Settings(
        session_secret="a" * 32, environment=Environment.development, knowledge_job_execution="inline"
    )
    assert settings.knowledge_job_execution == "inline"


def test_knowledge_job_execution_inline_is_accepted_in_test() -> None:
    settings = Settings(session_secret="a" * 32, environment=Environment.test, knowledge_job_execution="inline")
    assert settings.knowledge_job_execution == "inline"


@pytest.mark.parametrize("environment", [Environment.staging, Environment.production])
def test_knowledge_job_execution_inline_is_refused_outside_development_or_test(environment: Environment) -> None:
    with pytest.raises(ValueError, match="knowledge_job_execution"):
        Settings(session_secret="a" * 32, environment=environment, knowledge_job_execution="inline")


@pytest.mark.parametrize(
    "environment", [Environment.development, Environment.test, Environment.staging, Environment.production]
)
def test_knowledge_job_execution_worker_is_accepted_in_every_environment(environment: Environment) -> None:
    # TASK-0012 (§13.5/§13.7): KNOWLEDGE_MALWARE_SCANNER='none' (the
    # default) is refused outside development|test unless the
    # unavailable policy is 'skip' — explicit "clamd" here keeps this
    # environment-parametrized construction valid in staging/production
    # too, same precedent as knowledge_job_execution='worker' itself.
    # TASK-0015 (§15.11, DEC-04): and again for the embedding provider —
    # 'deterministic' (the default) is refused outside development|test,
    # so an explicit 'openai_compatible' with its complete triple is what
    # licenses this construction in staging/production. Same shape, third
    # time: an environment-gated refusal makes every environment-
    # parametrized Settings(...) name the production-safe value.
    settings = Settings(
        session_secret="a" * 32,
        environment=environment,
        knowledge_job_execution="worker",
        knowledge_malware_scanner="clamd",
        knowledge_embedding_provider="openai_compatible",
        knowledge_embedding_base_url="https://embeddings.invalid/v1",
        knowledge_embedding_model="fixture-embed-model",
        knowledge_embedding_api_key="sk-fixture-key",
    )
    assert settings.knowledge_job_execution == "worker"


def test_knowledge_job_execution_unknown_value_is_refused() -> None:
    with pytest.raises(ValueError, match="knowledge_job_execution"):
        Settings(session_secret="a" * 32, knowledge_job_execution="bogus")


def test_knowledge_sync_due_at_default_is_02_00() -> None:
    assert Settings(session_secret="a" * 32).knowledge_sync_due_at == "02:00"


@pytest.mark.parametrize("value", ["25:00", "2:00", "0200", ""])
def test_knowledge_sync_due_at_invalid_values_are_refused(value: str) -> None:
    with pytest.raises(ValueError, match="knowledge_sync_due_at"):
        Settings(session_secret="a" * 32, knowledge_sync_due_at=value)


def test_knowledge_sync_due_at_23_59_is_accepted() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_sync_due_at="23:59")
    assert settings.knowledge_sync_due_at == "23:59"


# ---------------------------------------------------------------------------
# TASK-0011 (contracts §12.8): file storage foundation's seven Settings
# fields — defaults, env var names, and the §12.8 fail-closed refusals,
# same discipline as the fields above.
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# TASK-0015 (phase2-contracts.md §15.10) — URL-sync crawl budget and the
# DEC-04 embedding-provider fields. Declared by subtask .6, which owns
# `api/config.py` for this task (EXP-0004: concurrent edits to a shared
# config file are the recorded failure mode); read by .3 (crawl) and .4
# (sync), neither of which declares one.
#
# Same fail-closed discipline as `_validate_file_processing_and_scanner`:
# a value outside its stated range is REFUSED, never clamped to the
# nearest legal one — a clamped KNOWLEDGE_CRAWL_CONCURRENCY=500 would
# silently run a 16-way crawl while its operator believed otherwise.
#
# The DEC-04 refusals themselves (openai_compatible with an incomplete
# base-URL/model/key triple; deterministic outside development|test) live
# in `tests/api/test_embedding_provider_selection.py` alongside the
# adapter selection they gate.
# ---------------------------------------------------------------------------

_TASK_0015_DEFAULTS = {
    "knowledge_embedding_base_url": None,
    "knowledge_embedding_model": None,
    "knowledge_embedding_api_key": None,
    "knowledge_embedding_timeout_s": 30.0,
    "knowledge_embedding_batch_size": 32,
    "knowledge_crawl_concurrency": 4,
    "knowledge_crawl_per_host": 1,
    "knowledge_crawl_page_attempts": 3,
    "knowledge_crawl_wall_clock_s": 1800,
    "knowledge_crawl_max_pages": 200,
}


def test_task_0015_settings_defaults_match_the_contract() -> None:
    settings = Settings(session_secret="a" * 32)
    for field, expected in _TASK_0015_DEFAULTS.items():
        assert getattr(settings, field) == expected, field


def test_task_0015_env_var_names_are_the_contract_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_TIMEOUT_S", "7.5")
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_BATCH_SIZE", "8")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_CONCURRENCY", "9")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_PER_HOST", "3")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_PAGE_ATTEMPTS", "2")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_WALL_CLOCK_S", "60")
    monkeypatch.setenv("KNOWLEDGE_CRAWL_MAX_PAGES", "11")
    settings = Settings(session_secret="a" * 32)
    assert settings.knowledge_embedding_timeout_s == 7.5
    assert settings.knowledge_embedding_batch_size == 8
    assert settings.knowledge_crawl_concurrency == 9
    assert settings.knowledge_crawl_per_host == 3
    assert settings.knowledge_crawl_page_attempts == 2
    assert settings.knowledge_crawl_wall_clock_s == 60
    assert settings.knowledge_crawl_max_pages == 11


@pytest.mark.parametrize("value", [0.0, -1.0])
def test_non_positive_embedding_timeout_is_refused(value: float) -> None:
    with pytest.raises(ValueError, match="knowledge_embedding_timeout_s"):
        Settings(session_secret="a" * 32, knowledge_embedding_timeout_s=value)


@pytest.mark.parametrize("value", [0, -1, 257])
def test_embedding_batch_size_outside_1_to_256_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_embedding_batch_size"):
        Settings(session_secret="a" * 32, knowledge_embedding_batch_size=value)


@pytest.mark.parametrize("value", [1, 256])
def test_embedding_batch_size_at_the_boundaries_is_accepted(value: int) -> None:
    assert Settings(session_secret="a" * 32, knowledge_embedding_batch_size=value).knowledge_embedding_batch_size == value


@pytest.mark.parametrize("value", [0, -1, 17])
def test_crawl_concurrency_outside_1_to_16_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_crawl_concurrency"):
        Settings(session_secret="a" * 32, knowledge_crawl_concurrency=value)


@pytest.mark.parametrize("value", [0, -1, 5])
def test_crawl_per_host_outside_1_to_4_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_crawl_per_host"):
        Settings(session_secret="a" * 32, knowledge_crawl_per_host=value)


def test_crawl_per_host_above_concurrency_is_refused() -> None:
    """§3d's cross-field rule: a per-host cap above the global cap could
    never bind, so accepting it would promise a per-host limit the crawl
    scheduler can never honour."""
    with pytest.raises(ValueError, match="knowledge_crawl_per_host"):
        Settings(session_secret="a" * 32, knowledge_crawl_concurrency=2, knowledge_crawl_per_host=3)


def test_crawl_per_host_equal_to_concurrency_is_accepted() -> None:
    settings = Settings(session_secret="a" * 32, knowledge_crawl_concurrency=2, knowledge_crawl_per_host=2)
    assert settings.knowledge_crawl_per_host == 2


@pytest.mark.parametrize("value", [0, -1, 6])
def test_crawl_page_attempts_outside_1_to_5_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_crawl_page_attempts"):
        Settings(session_secret="a" * 32, knowledge_crawl_page_attempts=value)


@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_crawl_wall_clock_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_crawl_wall_clock_s"):
        Settings(session_secret="a" * 32, knowledge_crawl_wall_clock_s=value)


@pytest.mark.parametrize("value", [0, -1, 2001])
def test_crawl_max_pages_outside_1_to_2000_is_refused(value: int) -> None:
    with pytest.raises(ValueError, match="knowledge_crawl_max_pages"):
        Settings(session_secret="a" * 32, knowledge_crawl_max_pages=value)


@pytest.mark.parametrize("value", [1, 2000])
def test_crawl_max_pages_at_the_boundaries_is_accepted(value: int) -> None:
    assert Settings(session_secret="a" * 32, knowledge_crawl_max_pages=value).knowledge_crawl_max_pages == value
