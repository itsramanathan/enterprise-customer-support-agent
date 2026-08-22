"""Stub AgentHarness. `executePlan` drives the tool-calling loop (ADR
0012-0013) by walking a declarative `script` — the ordered list of
downstream port calls this scenario configures — through a dispatch table.
The dispatch table is a lookup, not a decision: which entries exist and in
what order is scenario configuration (BLUEPRINT.md's "trajectory variation
comes from configuration, not adapter logic"), and each entry only forwards
to one already-stubbed port method."""
from __future__ import annotations

from enterprise_support_agent.domain.governance import PolicyDecision
from enterprise_support_agent.domain.plans import AgentPlan, ExecutionResult, ToolResult
from enterprise_support_agent.ports.agent_coordinator import AgentCoordinator
from enterprise_support_agent.ports.economics_gate import BudgetGate, SemanticCache
from enterprise_support_agent.ports.evaluation_engine import EvaluationEngine
from enterprise_support_agent.ports.human_collaboration import ApprovalQueue, HandoffGateway
from enterprise_support_agent.ports.tool_registry import ToolExecutor, ToolRegistry
from enterprise_support_agent.trace import emit


class ScriptedAgentHarness:
    def __init__(
        self,
        *,
        trace_id: str,
        session_id: str,
        script: list[str],
        tool_registry: ToolRegistry | None = None,
        tool_executor: ToolExecutor | None = None,
        agent_coordinator: AgentCoordinator | None = None,
        budget_gate: BudgetGate | None = None,
        semantic_cache: SemanticCache | None = None,
        evaluation_engine: EvaluationEngine | None = None,
        approval_queue: ApprovalQueue | None = None,
        handoff_gateway: HandoffGateway | None = None,
    ) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._script = script
        self._tool_registry = tool_registry
        self._tool_executor = tool_executor
        self._agent_coordinator = agent_coordinator
        self._budget_gate = budget_gate
        self._semantic_cache = semantic_cache
        self._evaluation_engine = evaluation_engine
        self._approval_queue = approval_queue
        self._handoff_gateway = handoff_gateway
        self._tool_results: list[ToolResult] = []
        self._response_override: str | None = None
        self._dispatch = {
            "tool_2pc": self._run_tool_2pc,
            "delegate": self._run_delegate,
            "budget_check": self._run_budget_check,
            "cache_check": self._run_cache_check,
            "shadow_sample": self._run_shadow_sample,
            "fallback_clarify": self._run_fallback_clarify,
        }

    def execute_plan(self, session_id: str, plan: AgentPlan) -> ExecutionResult:
        emit(
            "agent_runtime",
            "execute_plan",
            "action_tools",
            f"stub: executing plan steps={plan.steps}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        for step_name in self._script:
            self._dispatch[step_name]()
        response_text = self._response_override or "stub: response using selected context"
        return ExecutionResult(response_text=response_text, tool_results=self._tool_results)

    def _run_tool_2pc(self) -> None:
        assert self._tool_registry and self._tool_executor and self._approval_queue
        assert self._handoff_gateway
        self._tool_registry.lookup_tool("issue_refund")
        prepared_key = self._tool_executor.prepare("issue_refund", self._session_id)
        result = self._tool_executor.confirm(prepared_key)
        self._tool_results.append(result)

        if not result.success:
            # ADR 0023 rule 4: a non-allow decision means the tool is never
            # committed. `result.output` carries the canned policy effect
            # ("deny"/"escalate") that determines which downstream this
            # trajectory hands off to next.
            if result.output == "escalate":
                self._approval_queue.enqueue_escalation(
                    PolicyDecision(effect="escalate", reason="stub: tool call escalated")
                )
                self._response_override = "stub: escalated to human collaboration, awaiting approval"
            else:
                self._response_override = "stub: tool call denied by policy, action refused"
            return

        verified = self._tool_executor.validate_side_effect(result)
        if not verified:
            # ADR 0015: unknown/failed verification hands off for remediation
            # rather than ending like a clean commit.
            self._handoff_gateway.create_handoff(self._session_id, "verification-failure")
            self._response_override = "stub: side effect unverified, handed off for remediation"
        else:
            self._response_override = "stub: tool committed and verified"

    def _run_delegate(self) -> None:
        assert self._agent_coordinator
        task = self._agent_coordinator.route("billing_specialist", "stub payload", "plan-1")
        specialist_result = self._agent_coordinator.collect(task.task_id)
        if specialist_result.timed_out:
            # ADR 0028 rule 4: a delegation timeout falls back to the primary
            # harness, which is a distinct hand-back, not a silent retry.
            emit(
                "agent_runtime",
                "fallback_to_primary_harness",
                None,
                "stub: delegation timed out, primary harness resumed",
                session_id=self._session_id,
                trace_id=self._trace_id,
            )
            self._response_override = "stub: fallback to primary harness after delegation timeout"
        else:
            self._response_override = specialist_result.result_text

    def _run_fallback_clarify(self) -> None:
        # ADR 0010: a low-confidence intent routes to a clarification
        # fallback instead of the normal knowledge-grounded response.
        emit(
            "agent_runtime",
            "route_to_fallback_clarification",
            None,
            "stub: low-confidence intent routed to clarification",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        self._response_override = "stub: clarifying question"

    def _run_budget_check(self) -> None:
        assert self._budget_gate and self._approval_queue
        available = self._budget_gate.reserve("tenant-1", 4096)
        if not available:
            self._approval_queue.enqueue_escalation(
                PolicyDecision(effect="escalate", reason="stub: budget exhausted, degrade to human")
            )
            self._response_override = "stub: degraded to human escalation, budget exhausted"

    def _run_cache_check(self) -> None:
        assert self._semantic_cache
        cached = self._semantic_cache.get("stub-cache-key")
        if cached is not None:
            self._response_override = cached

    def _run_shadow_sample(self) -> None:
        assert self._evaluation_engine
        self._evaluation_engine.record_shadow_sample(self._session_id, "stub query")
