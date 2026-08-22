"""Value types for Agent Runtime, Action & Tools, and Agent Coordination
(ADR 0010-0015, 0028-0030)."""
from __future__ import annotations

from dataclasses import dataclass, field

from enterprise_support_agent.domain.messages import AgentIntent


@dataclass(frozen=True)
class AgentPlan:
    plan_id: str
    intent: AgentIntent
    steps: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ToolResult:
    tool_name: str
    success: bool
    output: str
    detail: str


@dataclass(frozen=True)
class ExecutionResult:
    response_text: str
    tool_results: list[ToolResult] = field(default_factory=list)


@dataclass(frozen=True)
class DelegationTask:
    task_id: str
    capability: str
    parent_plan_id: str


@dataclass(frozen=True)
class SpecialistResult:
    task_id: str
    result_text: str
    confidence: float
    timed_out: bool = False
