"""Strategy: control vs. candidate execution (ADR 0031). Stub — records a
canned shadow sample, returns a canned promotion decision."""
from __future__ import annotations

from enterprise_support_agent.trace import emit


class ShadowHarness:
    def __init__(self, *, trace_id: str, session_id: str, promoted: bool = False) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._promoted = promoted

    def record_shadow_sample(self, session_id: str, query: str) -> None:
        emit(
            "evaluation",
            "record_shadow_sample",
            None,
            "stub: recorded sample against candidate strategy",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )

    def evaluate_promotion_gate(self, candidate_name: str) -> bool:
        emit(
            "evaluation",
            "evaluate_promotion_gate",
            "agent_runtime" if self._promoted else None,
            f"stub: returned promoted={self._promoted} for {candidate_name}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return self._promoted
