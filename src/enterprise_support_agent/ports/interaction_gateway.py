"""ChannelAdapter, InteractionGateway ports (was IInteractionGateway.ts).
ADR 0025-0027."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.messages import ChannelEnvelope, UserMessage


class ChannelAdapter(Protocol):
    channel: str

    def ingest(self, raw_payload: str) -> UserMessage: ...

    def deliver(self, envelope: ChannelEnvelope) -> None: ...


class InteractionGateway(Protocol):
    def ingest(self, channel: str, raw_payload: str) -> UserMessage: ...

    def deliver(self, channel: str, envelope: ChannelEnvelope) -> None: ...

    def resolve_session(
        self, channel: str, channel_identity: str
    ) -> tuple[str, str]:
        """Returns (session_id, user_id)."""
        ...
