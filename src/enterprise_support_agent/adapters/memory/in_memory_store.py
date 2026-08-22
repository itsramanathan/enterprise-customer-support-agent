"""Stub MemoryStateStore, dict-backed. No real read/write semantics — every
call emits its trace event and returns a canned value."""
from __future__ import annotations

from enterprise_support_agent.domain.memory import SessionTurn, UserProfileMemory
from enterprise_support_agent.trace import emit


class InMemoryMemoryStateStore:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def get_conversation_history(self, session_id: str) -> list[SessionTurn]:
        emit(
            "memory",
            "get_conversation_history",
            "agent_runtime",
            "stub: returned 0 prior turns",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return []

    def get_user_profile(self, user_id: str) -> UserProfileMemory:
        emit(
            "memory",
            "get_user_profile",
            "agent_runtime",
            "stub: returned canned profile",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return UserProfileMemory(user_id=user_id, attributes={"tier": "standard"})

    def append_turn(self, session_id: str, turn: SessionTurn) -> None:
        emit(
            "memory",
            "append_turn",
            None,
            f"stub: appended {turn.role} turn",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
