"""RED-first tests making `chunking_fixed_window.py`'s stub real against
`ports.knowledge_ingestion.ChunkingStrategy.chunk(text, options) ->
list[str]` (ADR 0004, `docs/specs/phase2-contracts.md` §2, TASK-0004 c1-2).

The stub this replaces returned a canned `ChunkingOptions`, took only
`text`, and did no actual windowing — see the module's own former
docstring. This file exercises the REAL two-arg shape the port declares.
"""
from __future__ import annotations

from enterprise_support_agent.adapters.knowledge.chunking_fixed_window import (
    FixedWindowChunkingStrategy,
)
from enterprise_support_agent.domain.knowledge import ChunkingOptions


def _strategy() -> FixedWindowChunkingStrategy:
    return FixedWindowChunkingStrategy(trace_id="t-1", session_id="s-1")


def test_empty_text_returns_empty_list() -> None:
    options = ChunkingOptions(strategy_name="fixed_window", window_size=10, overlap=3)
    assert _strategy().chunk("", options) == []


def test_text_shorter_than_window_returns_one_chunk() -> None:
    options = ChunkingOptions(strategy_name="fixed_window", window_size=100, overlap=10)
    assert _strategy().chunk("short text", options) == ["short text"]


def test_exact_windows_and_overlap() -> None:
    text = "abcdefghijklmnopqrstuvwxy"  # 25 chars
    options = ChunkingOptions(strategy_name="fixed_window", window_size=10, overlap=3)
    chunks = _strategy().chunk(text, options)
    assert chunks == ["abcdefghij", "hijklmnopq", "opqrstuvwx", "vwxy"]


def test_no_chunk_is_ever_empty() -> None:
    text = "a" * 37
    options = ChunkingOptions(strategy_name="fixed_window", window_size=10, overlap=5)
    chunks = _strategy().chunk(text, options)
    assert all(chunk for chunk in chunks)


def test_zero_overlap_produces_disjoint_windows() -> None:
    text = "0123456789" * 3  # 30 chars
    options = ChunkingOptions(strategy_name="fixed_window", window_size=10, overlap=0)
    chunks = _strategy().chunk(text, options)
    assert chunks == ["0123456789", "0123456789", "0123456789"]
    assert "".join(chunks) == text


def test_reassembling_without_overlap_recovers_original_text() -> None:
    text = "The quick brown fox jumps over the lazy dog. " * 4
    options = ChunkingOptions(strategy_name="fixed_window", window_size=20, overlap=0)
    chunks = _strategy().chunk(text, options)
    assert "".join(chunks) == text
