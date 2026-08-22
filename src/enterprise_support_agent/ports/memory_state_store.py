"""MemoryStateStore port (was IMemoryStateStore.ts). ADR 0005-0009."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.memory import SessionTurn, UserProfileMemory


class MemoryStateStore(Protocol):
    def get_conversation_history(self, session_id: str) -> list[SessionTurn]: ...

    def get_user_profile(self, user_id: str) -> UserProfileMemory: ...

    def append_turn(self, session_id: str, turn: SessionTurn) -> None: ...
