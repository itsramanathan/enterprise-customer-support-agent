"""Strategy per ADR 0026: slack channel. Stub ingest/deliver, no real
transport."""
from __future__ import annotations

from enterprise_support_agent.domain.messages import ChannelEnvelope, UserMessage
from enterprise_support_agent.trace import emit


class SlackAdapter:
    channel = "slack"

    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def ingest(self, raw_payload: str) -> UserMessage:
        emit(
            "interaction",
            "slack.ingest",
            "agent_runtime",
            "stub: wrapped raw_payload into UserMessage",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return UserMessage(
            session_id=self._session_id,
            user_id="user-1",
            channel=self.channel,
            raw_text=raw_payload,
        )

    def deliver(self, envelope: ChannelEnvelope) -> None:
        emit(
            "interaction",
            "slack.deliver",
            None,
            "stub: delivered ChannelEnvelope",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
