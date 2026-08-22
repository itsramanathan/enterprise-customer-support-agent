"""Value types for the Memory & State boundary (ADR 0005-0009)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SessionTurn:
    turn_id: str
    session_id: str
    role: str
    text: str
    timestamp: str


@dataclass(frozen=True)
class UserProfileMemory:
    user_id: str
    attributes: dict[str, str] = field(default_factory=dict)
