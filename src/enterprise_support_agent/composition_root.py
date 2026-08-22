"""THE scaling seam (BLUEPRINT.md §4). Wires stub adapters to ports for one
Stage-1, single-process, in-memory run. A `ScenarioConfig` carries the canned
values a scenario configures its adapters to return — the only thing that
changes between trajectories — and `build` constructs a fresh adapter graph
from it. Nothing here decides anything; it assembles what the scenario says
to assemble."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from enterprise_support_agent.adapters.action_tools.registry import StubToolRegistry
from enterprise_support_agent.adapters.action_tools.two_phase_executor import (
    TwoPhaseToolExecutor,
)
from enterprise_support_agent.adapters.agent_runtime.harness import ScriptedAgentHarness
from enterprise_support_agent.adapters.agent_runtime.intent_classifier import (
    StubIntentClassifier,
)
from enterprise_support_agent.adapters.agent_runtime.planner import StubPlanner
from enterprise_support_agent.adapters.coordination.capability_router import CapabilityRouter
from enterprise_support_agent.adapters.economics.in_memory_budget_gate import (
    InMemoryBudgetGate,
    InMemorySemanticCache,
)
from enterprise_support_agent.adapters.evaluation.shadow_harness import ShadowHarness
from enterprise_support_agent.adapters.governance.guardrail_cascade import GuardrailCascade
from enterprise_support_agent.adapters.human_collaboration.in_memory_approval_queue import (
    InMemoryApprovalQueue,
)
from enterprise_support_agent.adapters.interaction.email_adapter import EmailAdapter
from enterprise_support_agent.adapters.interaction.gateway import ChannelGateway
from enterprise_support_agent.adapters.interaction.slack_adapter import SlackAdapter
from enterprise_support_agent.adapters.interaction.sms_adapter import SmsAdapter
from enterprise_support_agent.adapters.interaction.voice_adapter import VoiceAdapter
from enterprise_support_agent.adapters.interaction.web_chat_adapter import WebChatAdapter
from enterprise_support_agent.adapters.knowledge.in_memory_knowledge_engine import (
    InMemoryKnowledgeEngine,
)
from enterprise_support_agent.adapters.memory.in_memory_store import InMemoryMemoryStateStore
from enterprise_support_agent.adapters.platform.local_platform_runtime import (
    LocalPlatformRuntime,
)
from enterprise_support_agent.orchestrator import Orchestrator
from enterprise_support_agent.ports.interaction_gateway import ChannelAdapter


@dataclass(frozen=True)
class ScenarioConfig:
    name: str
    channel: str = "web_chat"
    input_passed: bool = True
    output_passed: bool = True
    low_confidence: bool = False
    policy_effect: str = "allow"
    harness_script: list[str] = field(default_factory=list)
    side_effect_verified: bool = True
    delegation_timed_out: bool = False
    budget_available: bool = True
    cache_hit: bool = False
    shadow_promoted: bool = False


@dataclass(frozen=True)
class Runtime:
    trace_id: str
    session_id: str
    orchestrator: Orchestrator
    gateway: ChannelGateway
    knowledge_engine: InMemoryKnowledgeEngine
    platform_runtime: LocalPlatformRuntime


def build(scenario: ScenarioConfig) -> Runtime:
    trace_id = str(uuid.uuid4())
    session_id = f"session-{scenario.name}"
    ctx = {"trace_id": trace_id, "session_id": session_id}

    guardrail = GuardrailCascade(
        input_passed=scenario.input_passed,
        output_passed=scenario.output_passed,
        policy_effect=scenario.policy_effect,
        **ctx,
    )
    memory = InMemoryMemoryStateStore(**ctx)
    knowledge = InMemoryKnowledgeEngine(**ctx)
    intent_classifier = StubIntentClassifier(low_confidence=scenario.low_confidence, **ctx)
    planner = StubPlanner(**ctx)

    tool_registry = StubToolRegistry(**ctx)
    tool_executor = TwoPhaseToolExecutor(
        governance=guardrail, side_effect_verified=scenario.side_effect_verified, **ctx
    )
    agent_coordinator = CapabilityRouter(
        delegation_timed_out=scenario.delegation_timed_out, **ctx
    )
    budget_gate = InMemoryBudgetGate(budget_available=scenario.budget_available, **ctx)
    semantic_cache = InMemorySemanticCache(cache_hit=scenario.cache_hit, **ctx)
    evaluation_engine = ShadowHarness(promoted=scenario.shadow_promoted, **ctx)
    approval_queue = InMemoryApprovalQueue(**ctx)

    harness = ScriptedAgentHarness(
        script=scenario.harness_script,
        tool_registry=tool_registry,
        tool_executor=tool_executor,
        agent_coordinator=agent_coordinator,
        budget_gate=budget_gate,
        semantic_cache=semantic_cache,
        evaluation_engine=evaluation_engine,
        approval_queue=approval_queue,
        handoff_gateway=approval_queue,
        **ctx,
    )

    orchestrator = Orchestrator(
        guardrail=guardrail,
        memory=memory,
        intent_classifier=intent_classifier,
        knowledge=knowledge,
        planner=planner,
        harness=harness,
    )

    channel_adapters: dict[str, ChannelAdapter] = {
        "web_chat": WebChatAdapter(**ctx),
        "email": EmailAdapter(**ctx),
        "sms": SmsAdapter(**ctx),
        "voice": VoiceAdapter(**ctx),
        "slack": SlackAdapter(**ctx),
    }
    gateway = ChannelGateway(adapters=channel_adapters, **ctx)
    platform_runtime = LocalPlatformRuntime(**ctx)

    return Runtime(
        trace_id=trace_id,
        session_id=session_id,
        orchestrator=orchestrator,
        gateway=gateway,
        knowledge_engine=knowledge,
        platform_runtime=platform_runtime,
    )
