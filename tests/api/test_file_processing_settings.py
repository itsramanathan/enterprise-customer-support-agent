"""TASK-0012 group (b) (`docs/specs/phase2-contracts.md` §13.7): the
parser-ceiling and malware-scanner `Settings` fields — fail-closed
validators (`_validate_file_processing_and_scanner`,
`api/config.py`) and the drift test pinning their defaults against this
module's docstring + `.env.example`, same shape as
`tests/api/test_config_defaults_drift.py`/`test_storage_settings_proofs.py`.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from enterprise_support_agent.api.config import Environment, Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = REPO_ROOT / ".env.example"
CONFIG_PY = REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "config.py"

_DEFAULTS = {
    "knowledge_parse_max_decompressed_bytes": 209_715_200,
    "knowledge_parse_max_pages": 500,
    # §13.7 as amended 2026-08-29: "= KNOWLEDGE_MAX_CONTENT_CHARS's
    # default (200000)" rather than an independent literal — see
    # api/config.py's knowledge_parse_max_chars docstring entry.
    "knowledge_parse_max_chars": 200_000,
    # §13.7 as amended 2026-08-29 — see api/config.py's
    # knowledge_parse_timeout_s docstring entry for the full history
    # (the original literal 60 coincided with
    # knowledge_job_lease_seconds' own pre-existing 60 default, violating
    # this field's own < invariant at construction).
    "knowledge_parse_timeout_s": 30,
    "knowledge_parse_memory_mb": 512,
    "knowledge_malware_scanner": "none",
    "knowledge_malware_unavailable_policy": "refuse",
    "knowledge_clamd_host": "clamd",
    "knowledge_clamd_port": 3310,
    "knowledge_clamd_timeout_s": 30,
    # TASK-0012 group (c) memory enforcement policy (§13.3 memory
    # enforcement policy, in-task revision 2026-08-29).
    "knowledge_parse_memory_enforcement": "rlimit",
}


def test_parse_and_scanner_defaults_match_the_contract() -> None:
    # _env_file=None (pydantic-settings' documented bypass): a defaults
    # test must not observe the operator's repo-root .env — e.g. a dev
    # host that sets KNOWLEDGE_CLAMD_HOST=127.0.0.1 because the compose
    # `clamd` profile is reachable on loopback would otherwise make this
    # test fail on that machine even though nothing is broken.
    settings = Settings(_env_file=None, session_secret="a" * 32)  # type: ignore[call-arg]
    for field, expected in _DEFAULTS.items():
        assert getattr(settings, field) == expected, field


_ENV_VAR_OVERRIDES: dict[str, object] = {
    "knowledge_parse_max_decompressed_bytes": 999,
    "knowledge_parse_max_pages": 999,
    "knowledge_parse_max_chars": 999,
    "knowledge_parse_timeout_s": 5,
    "knowledge_parse_memory_mb": 999,
    "knowledge_malware_scanner": "clamd",
    "knowledge_malware_unavailable_policy": "skip",
    "knowledge_clamd_host": "clamd-override",
    "knowledge_clamd_port": 9999,
    "knowledge_clamd_timeout_s": 5,
    "knowledge_parse_memory_enforcement": "none",
}


@pytest.mark.parametrize("field", list(_DEFAULTS))
def test_every_field_env_var_name_is_the_contract_name(field: str, monkeypatch: pytest.MonkeyPatch) -> None:
    env_var = field.upper()
    override = _ENV_VAR_OVERRIDES[field]
    monkeypatch.setenv(env_var, str(override))
    settings = Settings(session_secret="a" * 32)
    assert getattr(settings, field) == override, field


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("knowledge_parse_max_decompressed_bytes", 0),
        ("knowledge_parse_max_decompressed_bytes", -1),
        ("knowledge_parse_max_pages", 0),
        ("knowledge_parse_max_pages", -1),
        ("knowledge_parse_max_chars", 0),
        ("knowledge_parse_max_chars", -1),
        ("knowledge_parse_timeout_s", 0),
        ("knowledge_parse_timeout_s", -1),
        ("knowledge_parse_memory_mb", 0),
        ("knowledge_parse_memory_mb", -1),
        ("knowledge_clamd_host", ""),
        ("knowledge_clamd_port", 0),
        ("knowledge_clamd_port", -1),
        ("knowledge_clamd_timeout_s", 0),
        ("knowledge_clamd_timeout_s", -1),
    ],
)
def test_every_parse_and_scanner_setting_is_refused_when_invalid(field: str, value: object) -> None:
    with pytest.raises(ValueError, match=field):
        Settings(session_secret="a" * 32, **{field: value})  # type: ignore[arg-type]


def test_malware_scanner_must_be_none_or_clamd() -> None:
    with pytest.raises(ValueError, match="knowledge_malware_scanner"):
        Settings(session_secret="a" * 32, knowledge_malware_scanner="sophos")


def test_malware_unavailable_policy_must_be_refuse_or_skip() -> None:
    with pytest.raises(ValueError, match="knowledge_malware_unavailable_policy"):
        Settings(session_secret="a" * 32, knowledge_malware_unavailable_policy="ignore")


def test_scanner_none_is_refused_outside_development_and_test_unless_policy_is_skip() -> None:
    with pytest.raises(ValueError, match="knowledge_malware_scanner"):
        Settings(
            session_secret="a" * 32,
            environment=Environment.production,
            # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
            # outside development|test, so an explicit provider with its complete
            # base-URL/model/key triple is what licenses this construction --
            # same precedent as knowledge_job_execution="worker" and
            # knowledge_malware_scanner="clamd".
            knowledge_embedding_provider="openai_compatible",
            knowledge_embedding_base_url="https://embeddings.invalid/v1",
            knowledge_embedding_model="fixture-embed-model",
            knowledge_embedding_api_key="sk-fixture-key",
            knowledge_malware_scanner="none",
            knowledge_job_execution="worker",
        )
    # Explicit skip policy licenses it.
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.production,
        # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
        # outside development|test, so an explicit provider with its complete
        # base-URL/model/key triple is what licenses this construction --
        # same precedent as knowledge_job_execution="worker" and
        # knowledge_malware_scanner="clamd".
        knowledge_embedding_provider="openai_compatible",
        knowledge_embedding_base_url="https://embeddings.invalid/v1",
        knowledge_embedding_model="fixture-embed-model",
        knowledge_embedding_api_key="sk-fixture-key",
        knowledge_malware_scanner="none",
        knowledge_malware_unavailable_policy="skip",
        knowledge_job_execution="worker",
    )
    assert settings.knowledge_malware_scanner == "none"
    # development/test license it without the skip policy.
    for env in (Environment.development, Environment.test):
        settings = Settings(session_secret="a" * 32, environment=env, knowledge_malware_scanner="none")
        assert settings.knowledge_malware_scanner == "none"
    # clamd is accepted in production regardless of policy.
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.production,
        # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
        # outside development|test, so an explicit provider with its complete
        # base-URL/model/key triple is what licenses this construction --
        # same precedent as knowledge_job_execution="worker" and
        # knowledge_malware_scanner="clamd".
        knowledge_embedding_provider="openai_compatible",
        knowledge_embedding_base_url="https://embeddings.invalid/v1",
        knowledge_embedding_model="fixture-embed-model",
        knowledge_embedding_api_key="sk-fixture-key",
        knowledge_malware_scanner="clamd",
        knowledge_job_execution="worker",
    )
    assert settings.knowledge_malware_scanner == "clamd"


def test_memory_enforcement_must_be_rlimit_or_none() -> None:
    with pytest.raises(ValueError, match="knowledge_parse_memory_enforcement"):
        Settings(session_secret="a" * 32, knowledge_parse_memory_enforcement="best-effort")


def test_memory_enforcement_none_is_refused_outside_development_and_test_with_no_skip_override() -> None:
    """Unlike `knowledge_malware_scanner`'s `none`+`unavailable_policy=skip`
    pairing, there is NO escape hatch here — §13.3 memory enforcement
    policy: production must always enforce a memory ceiling."""
    # `knowledge_malware_scanner="clamd"` on every production construction
    # below so the PRE-EXISTING malware-scanner production refusal never
    # masks the memory-enforcement refusal this test targets.
    with pytest.raises(ValueError, match="knowledge_parse_memory_enforcement"):
        Settings(
            session_secret="a" * 32,
            environment=Environment.production,
            # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
            # outside development|test, so an explicit provider with its complete
            # base-URL/model/key triple is what licenses this construction --
            # same precedent as knowledge_job_execution="worker" and
            # knowledge_malware_scanner="clamd".
            knowledge_embedding_provider="openai_compatible",
            knowledge_embedding_base_url="https://embeddings.invalid/v1",
            knowledge_embedding_model="fixture-embed-model",
            knowledge_embedding_api_key="sk-fixture-key",
            knowledge_malware_scanner="clamd",
            knowledge_parse_memory_enforcement="none",
            knowledge_job_execution="worker",
        )
    # development/test license "none" (local dev on a host that cannot
    # install RLIMIT_AS/RLIMIT_DATA).
    for env in (Environment.development, Environment.test):
        settings = Settings(session_secret="a" * 32, environment=env, knowledge_parse_memory_enforcement="none")
        assert settings.knowledge_parse_memory_enforcement == "none"
    # "rlimit" is accepted in production.
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.production,
        # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
        # outside development|test, so an explicit provider with its complete
        # base-URL/model/key triple is what licenses this construction --
        # same precedent as knowledge_job_execution="worker" and
        # knowledge_malware_scanner="clamd".
        knowledge_embedding_provider="openai_compatible",
        knowledge_embedding_base_url="https://embeddings.invalid/v1",
        knowledge_embedding_model="fixture-embed-model",
        knowledge_embedding_api_key="sk-fixture-key",
        knowledge_malware_scanner="clamd",
        knowledge_parse_memory_enforcement="rlimit",
        knowledge_job_execution="worker",
    )
    assert settings.knowledge_parse_memory_enforcement == "rlimit"


def test_parse_timeout_must_be_below_job_lease_and_max_chars_below_max_content_chars() -> None:
    with pytest.raises(ValueError, match="knowledge_parse_timeout_s"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=60, knowledge_parse_timeout_s=60)
    with pytest.raises(ValueError, match="knowledge_parse_timeout_s"):
        Settings(session_secret="a" * 32, knowledge_job_lease_seconds=60, knowledge_parse_timeout_s=90)
    settings = Settings(session_secret="a" * 32, knowledge_job_lease_seconds=60, knowledge_parse_timeout_s=59)
    assert settings.knowledge_parse_timeout_s == 59

    # TASK-0013 (§17.1): knowledge_preview_text_max_chars carries the same
    # `<=` refusal against knowledge_max_content_chars, and its default
    # (2000) exceeds the 100 these cases lower the ceiling to — so it is
    # overridden alongside, exactly as knowledge_parse_max_chars once had
    # to be in test_knowledge_config_fields.py.
    with pytest.raises(ValueError, match="knowledge_parse_max_chars"):
        Settings(
            session_secret="a" * 32, knowledge_max_content_chars=100,
            knowledge_preview_text_max_chars=100, knowledge_parse_max_chars=101,
        )
    settings = Settings(
        session_secret="a" * 32, knowledge_max_content_chars=100,
        knowledge_preview_text_max_chars=100, knowledge_parse_max_chars=100,
    )
    assert settings.knowledge_parse_max_chars == 100


def _docstring_default(field_upper: str) -> str:
    text = CONFIG_PY.read_text(encoding="utf-8")
    match = re.search(rf"{field_upper}\b.*?\(default:\s*([^)]+)\)", text, re.DOTALL)
    assert match, f"no docstring '(default: ...)' entry found for {field_upper}"
    return match.group(1).strip().strip('"').strip()


def test_parse_and_scanner_defaults_match_env_example_and_docstring() -> None:
    env_text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for field, expected in _DEFAULTS.items():
        env_var = field.upper()
        # .env.example: commented-out KNOWLEDGE_X=value line carries the
        # default (uncomment-to-override convention this file already
        # uses throughout — see test_storage_settings_proofs.py's sibling
        # fields for the same shape).
        match = re.search(rf"^# {env_var}=(.+)$", env_text, re.MULTILINE)
        assert match, f"{env_var} has no commented default line in .env.example"
        assert match.group(1).strip() == str(expected), field

    # Docstring: at least the numeric/enum-ish ceilings state "(default: N)"
    # somewhere in config.py's module docstring, in the same style every
    # other field in this module already documents itself.
    assert "209715200" in _docstring_default("KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES") or "209_715_200" in CONFIG_PY.read_text(
        encoding="utf-8"
    )
    assert "30" in _docstring_default("KNOWLEDGE_CLAMD_TIMEOUT_S")
