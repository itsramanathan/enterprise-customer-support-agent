"""python -m enterprise_support_agent.demo (BLUEPRINT.md §6).

Runs 20 labelled trajectories through the walking skeleton. Each trajectory
is one `ScenarioConfig` — the scenario table below is the only place
per-trajectory variation is declared; no adapter branches on trajectory
identity. After all 20 runs, prints a compact comparison table.
"""
from __future__ import annotations

import json

from enterprise_support_agent.composition_root import Runtime, ScenarioConfig, build
from enterprise_support_agent.domain.knowledge import ConflictEvent
from enterprise_support_agent.domain.messages import ChannelEnvelope
from enterprise_support_agent.trace import log_path

SCENARIOS: list[ScenarioConfig] = [
    ScenarioConfig(name="happy_path_knowledge_answer"),
    ScenarioConfig(name="guardrail_block_input_rail", input_passed=False),
    ScenarioConfig(name="guardrail_block_output_rail", output_passed=False),
    ScenarioConfig(
        name="policy_deny_tool_call", policy_effect="deny", harness_script=["tool_2pc"]
    ),
    ScenarioConfig(
        name="policy_escalate_to_human",
        policy_effect="escalate",
        harness_script=["tool_2pc"],
    ),
    ScenarioConfig(
        name="low_confidence_intent_fallback",
        low_confidence=True,
        harness_script=["fallback_clarify"],
    ),
    ScenarioConfig(name="two_phase_tool_commit", harness_script=["tool_2pc"]),
    ScenarioConfig(
        name="side_effect_verification_failure",
        harness_script=["tool_2pc"],
        side_effect_verified=False,
    ),
    ScenarioConfig(name="delegate_to_specialist", harness_script=["delegate"]),
    ScenarioConfig(
        name="delegation_timeout_fallback",
        harness_script=["delegate"],
        delegation_timed_out=True,
    ),
    ScenarioConfig(
        name="budget_exhausted_degrade",
        harness_script=["budget_check"],
        budget_available=False,
    ),
    ScenarioConfig(name="semantic_cache_hit", harness_script=["cache_check"], cache_hit=True),
    ScenarioConfig(name="shadow_evaluation_sample", harness_script=["shadow_sample"]),
    ScenarioConfig(name="knowledge_conflict_event"),
    ScenarioConfig(name="nightly_batch_sync"),
    ScenarioConfig(name="platform_health_check"),
    ScenarioConfig(name="channel_email", channel="email"),
    ScenarioConfig(name="channel_sms", channel="sms"),
    ScenarioConfig(name="channel_voice", channel="voice"),
    ScenarioConfig(name="channel_slack", channel="slack"),
]

# Trajectories that call an out-of-band port directly instead of running
# handle_user_request — these are upstream/downstream or async per
# docs/COMPONENT_CONNECTIONS.md §3, not part of the 8-step in-line path.
OUT_OF_BAND = {"knowledge_conflict_event", "nightly_batch_sync", "platform_health_check"}


def _run_scenario(scenario: ScenarioConfig) -> dict[str, str]:
    runtime = build(scenario)

    if scenario.name in OUT_OF_BAND:
        outcome = _run_out_of_band(scenario, runtime)
    else:
        message = runtime.gateway.ingest(scenario.channel, "stub: user raw payload")
        outcome = runtime.orchestrator.handle_user_request(message)
        runtime.gateway.deliver(
            scenario.channel,
            ChannelEnvelope(
                channel=scenario.channel,
                channel_identity="stub-identity",
                raw_payload=outcome,
                auth_scheme="stub",
                auth_strength="stub",
            ),
        )

    events = _events_for_trace(runtime.trace_id)
    components_touched = ",".join(dict.fromkeys(event["component"] for event in events))
    return {
        "trajectory": scenario.name,
        "trace_id": runtime.trace_id,
        "steps": str(len(events)),
        "outcome": outcome[:40],
        "components": components_touched,
    }


def _run_out_of_band(scenario: ScenarioConfig, runtime: Runtime) -> str:
    if scenario.name == "knowledge_conflict_event":
        runtime.knowledge_engine.publish_conflict_event(
            ConflictEvent(chunk_ids=["kb-1", "kb-2"], reason="stub: conflicting refund policy")
        )
        return "conflict_event_published"
    if scenario.name == "nightly_batch_sync":
        runtime.knowledge_engine.run_nightly_batch_sync()
        return "batch_sync_complete"
    runtime.platform_runtime.get_health()
    return "platform_health_checked"


def _events_for_trace(trace_id: str) -> list[dict[str, str]]:
    try:
        with open(log_path(), encoding="utf-8") as f:
            all_events = [json.loads(line) for line in f]
    except FileNotFoundError:
        return []
    return [event for event in all_events if event["trace_id"] == trace_id]


def main() -> None:
    summary_rows = []
    for scenario in SCENARIOS:
        print(f"\n=== trajectory: {scenario.name} ===")
        summary_rows.append(_run_scenario(scenario))

    print("\n=== summary ===")
    header = f"{'trajectory':<34} {'steps':>6}  {'outcome':<42} components"
    print(header)
    print("-" * len(header))
    for row in summary_rows:
        print(
            f"{row['trajectory']:<34} {row['steps']:>6}  {row['outcome']:<42} {row['components']}"
        )


if __name__ == "__main__":
    main()
