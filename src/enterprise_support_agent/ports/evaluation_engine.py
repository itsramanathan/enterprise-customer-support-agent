"""EvaluationEngine port (was IEvaluationEngine.ts). ADR 0031-0033."""
from __future__ import annotations

from typing import Protocol


class EvaluationEngine(Protocol):
    def record_shadow_sample(self, session_id: str, query: str) -> None: ...

    def evaluate_promotion_gate(self, candidate_name: str) -> bool:
        """Returns whether the candidate strategy is promoted."""
        ...
