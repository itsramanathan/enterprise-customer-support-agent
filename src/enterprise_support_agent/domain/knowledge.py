"""Value types for the Knowledge boundary (ADR 0001, 0002, 0004)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChunkingOptions:
    strategy_name: str
    window_size: int


@dataclass(frozen=True)
class KnowledgeChunk:
    chunk_id: str
    source: str
    text: str
    score: float


@dataclass(frozen=True)
class ContextSelectionResult:
    selected_chunks: list[KnowledgeChunk] = field(default_factory=list)
    rationale: str = ""


@dataclass(frozen=True)
class ConflictEvent:
    chunk_ids: list[str]
    reason: str
