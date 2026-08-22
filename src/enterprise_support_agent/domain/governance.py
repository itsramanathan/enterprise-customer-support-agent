"""Value types for the Governance & Safety boundary (ADR 0021-0024)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class GuardrailCheckResult:
    passed: bool
    violated_policies: list[str] = field(default_factory=list)
    sanitized_content: str = ""


@dataclass(frozen=True)
class PolicyEvaluationRequest:
    action_name: str
    actor: str
    context: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyDecision:
    effect: str  # "allow" | "deny" | "escalate"
    reason: str
