"""Value types crossing the Interaction Gateway / Agent Runtime boundary.

Frozen dataclasses only — no behavior, per BLUEPRINT.md §3.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChannelEnvelope:
    channel: str
    channel_identity: str
    raw_payload: str
    auth_scheme: str
    auth_strength: str


@dataclass(frozen=True)
class UserMessage:
    session_id: str
    user_id: str
    channel: str
    raw_text: str
    sanitized_text: str | None = None


@dataclass(frozen=True)
class AgentIntent:
    primary_intent: str
    confidence: float
    is_low_confidence: bool = False
    entities: dict[str, str] = field(default_factory=dict)
