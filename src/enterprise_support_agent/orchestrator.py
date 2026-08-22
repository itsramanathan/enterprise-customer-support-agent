"""Mediator: the 8-step handle_user_request trajectory
(docs/COMPONENT_CONNECTIONS.md §1). Calls ports in a fixed order; the only
control flow is the two fail-closed short-circuits the source trajectory
itself specifies (blocked input, blocked output) — no other decision is made
here."""
from __future__ import annotations

import uuid

from enterprise_support_agent.domain.governance import GuardrailCheckResult
from enterprise_support_agent.domain.memory import SessionTurn
from enterprise_support_agent.domain.messages import UserMessage
from enterprise_support_agent.ports.agent_runtime import AgentHarness, IntentClassifier, Planner
from enterprise_support_agent.ports.governance_guardrail import GovernanceGuardrail
from enterprise_support_agent.ports.knowledge_engine import KnowledgeEngine
from enterprise_support_agent.ports.memory_state_store import MemoryStateStore


class Orchestrator:
    def __init__(
        self,
        *,
        guardrail: GovernanceGuardrail,
        memory: MemoryStateStore,
        intent_classifier: IntentClassifier,
        knowledge: KnowledgeEngine,
        planner: Planner,
        harness: AgentHarness,
    ) -> None:
        self._guardrail = guardrail
        self._memory = memory
        self._intent_classifier = intent_classifier
        self._knowledge = knowledge
        self._planner = planner
        self._harness = harness

    def handle_user_request(self, message: UserMessage) -> str:
        # Step 1 — Governance & Safety: verify_input_message
        input_check = self._guardrail.verify_input_message(message.raw_text)
        if not input_check.passed:
            return self._blocked_response(input_check)

        # Step 2 — Memory & State: history + profile
        self._memory.get_conversation_history(message.session_id)
        self._memory.get_user_profile(message.user_id)

        # Step 3 — Agent Runtime: classify_intent
        sanitized_message = UserMessage(
            session_id=message.session_id,
            user_id=message.user_id,
            channel=message.channel,
            raw_text=message.raw_text,
            sanitized_text=input_check.sanitized_content,
        )
        intent = self._intent_classifier.classify_intent(sanitized_message)

        # Step 4 — Knowledge: retrieve_candidates then select_context
        candidates = self._knowledge.retrieve_candidates(intent.primary_intent)
        context_selection = self._knowledge.select_context(intent.primary_intent, candidates)

        # Step 5 — Agent Runtime: generate_plan
        plan = self._planner.generate_plan(intent, context_selection.selected_chunks)

        # Step 6 — Agent Runtime -> Action & Tools: execute_plan
        execution_result = self._harness.execute_plan(message.session_id, plan)

        # Step 7 — Governance & Safety: verify_output_response
        output_check = self._guardrail.verify_output_response(execution_result.response_text)
        if not output_check.passed:
            return self._blocked_response(output_check)
        final_response = output_check.sanitized_content

        # Step 8 — Memory & State: append_turn x2 (user turn, agent turn)
        self._memory.append_turn(
            message.session_id,
            SessionTurn(
                turn_id=str(uuid.uuid4()),
                session_id=message.session_id,
                role="user",
                text=message.raw_text,
                timestamp="stub-timestamp",
            ),
        )
        self._memory.append_turn(
            message.session_id,
            SessionTurn(
                turn_id=str(uuid.uuid4()),
                session_id=message.session_id,
                role="agent",
                text=final_response,
                timestamp="stub-timestamp",
            ),
        )
        return final_response

    def _blocked_response(self, check: GuardrailCheckResult) -> str:
        return f"blocked: {', '.join(check.violated_policies) or 'guardrail rejection'}"
