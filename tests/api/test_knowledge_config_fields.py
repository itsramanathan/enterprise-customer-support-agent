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

from enterprise_support_agent.api.config import Settings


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
    settings = Settings(session_secret="a" * 32)
    assert settings.knowledge_embedding_provider == "deterministic"
    assert settings.knowledge_chunk_window_chars == 500
    assert settings.knowledge_chunk_overlap_chars == 50
    assert settings.knowledge_max_content_chars == 1000
    assert settings.knowledge_preview_max_limit == 5
