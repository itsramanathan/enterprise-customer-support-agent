"""InteractionGateway: ingest/deliver/resolve_session. Dispatches by channel
name to the matching ChannelAdapter (a lookup table, per ADR 0026 §5's
Strategy precedent) — no per-channel logic lives here."""
from __future__ import annotations

from enterprise_support_agent.domain.messages import ChannelEnvelope, UserMessage
from enterprise_support_agent.ports.interaction_gateway import ChannelAdapter
from enterprise_support_agent.trace import emit


class ChannelGateway:
    def __init__(
        self,
        *,
        trace_id: str,
        session_id: str,
        adapters: dict[str, ChannelAdapter],
    ) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._adapters = adapters

    def ingest(self, channel: str, raw_payload: str) -> UserMessage:
        return self._adapters[channel].ingest(raw_payload)

    def deliver(self, channel: str, envelope: ChannelEnvelope) -> None:
        self._adapters[channel].deliver(envelope)

    def resolve_session(self, channel: str, channel_identity: str) -> tuple[str, str]:
        emit(
            "interaction",
            "resolve_session",
            "memory",
            f"stub: resolved {channel}:{channel_identity} to canned ids",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return self._session_id, "user-1"
