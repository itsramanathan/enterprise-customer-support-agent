"""Stub IntentClassifier. The confidence level returned is scenario
configuration (constructor argument), never computed."""
from __future__ import annotations

from enterprise_support_agent.domain.messages import AgentIntent, UserMessage
from enterprise_support_agent.trace import emit


class StubIntentClassifier:
    def __init__(
        self, *, trace_id: str, session_id: str, low_confidence: bool = False
    ) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._low_confidence = low_confidence

    def classify_intent(self, message: UserMessage) -> AgentIntent:
        confidence = 0.35 if self._low_confidence else 0.92
        emit(
            "agent_runtime",
            "classify_intent",
            "knowledge",
            f"stub: returned intent=account_help confidence={confidence}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return AgentIntent(
            primary_intent="account_help",
            confidence=confidence,
            is_low_confidence=self._low_confidence,
        )
