"""Asserts the 8-step trajectory emits its steps in the documented order
(docs/COMPONENT_CONNECTIONS.md §1), and that every demo trajectory produces
well-formed JSONL trace lines.

Each test points ENTERPRISE_SUPPORT_AGENT_TRACE_LOG at its own pytest
tmp_path file so a test run never appends to (and never doubles) the demo's
own logs/trace.log."""
from __future__ import annotations

import json

import pytest

from enterprise_support_agent.composition_root import ScenarioConfig, build
from enterprise_support_agent.demo import SCENARIOS, _run_scenario
from enterprise_support_agent.trace import TraceEvent

EXPECTED_ACTIONS_IN_ORDER = [
    "input_rail.check",
    "dialog_rail.check",
    "get_conversation_history",
    "get_user_profile",
    "classify_intent",
    "retrieve_candidates",
    "select_context",
    "generate_plan",
    "execute_plan",
    "output_rail.check",
    "append_turn",
    "append_turn",
]


@pytest.fixture(autouse=True)
def isolated_trace_log(tmp_path, monkeypatch):
    monkeypatch.setenv("ENTERPRISE_SUPPORT_AGENT_TRACE_LOG", str(tmp_path / "trace.log"))


def _events_for(trace_id: str) -> list[dict]:
    from enterprise_support_agent.trace import log_path

    with open(log_path(), encoding="utf-8") as f:
        return [json.loads(line) for line in f if json.loads(line)["trace_id"] == trace_id]


def test_happy_path_emits_eight_step_trajectory_in_order():
    scenario = ScenarioConfig(name="test_happy_path")
    runtime = build(scenario)
    message = runtime.gateway.ingest(scenario.channel, "test raw payload")
    runtime.orchestrator.handle_user_request(message)

    events = _events_for(runtime.trace_id)
    actions = [e["action"] for e in events if e["component"] != "interaction"]

    assert actions == EXPECTED_ACTIONS_IN_ORDER


def test_guardrail_input_block_short_circuits_before_memory_step():
    scenario = ScenarioConfig(name="test_input_block", input_passed=False)
    runtime = build(scenario)
    message = runtime.gateway.ingest(scenario.channel, "test raw payload")
    response = runtime.orchestrator.handle_user_request(message)

    events = _events_for(runtime.trace_id)
    actions = [e["action"] for e in events if e["component"] != "interaction"]

    assert actions == ["input_rail.check"]
    assert response.startswith("blocked:")


def test_every_scenario_produces_well_formed_jsonl_lines():
    from enterprise_support_agent.trace import log_path

    for scenario in SCENARIOS:
        row = _run_scenario(scenario)
        assert int(row["steps"]) > 0

    with open(log_path(), encoding="utf-8") as f:
        for line in f:
            event = TraceEvent(**json.loads(line))
            assert event.trace_id
            assert event.component
            assert event.action


def test_twenty_trajectories_are_all_distinct_paths():
    """The user's acceptance criterion: every trajectory must trace a
    genuinely different sequence of (component, action) pairs, not the same
    path with different strings."""
    assert len(SCENARIOS) == 20

    sequences = set()
    for scenario in SCENARIOS:
        row = _run_scenario(scenario)
        events = _events_for(row["trace_id"])
        sequence = tuple((e["component"], e["action"]) for e in events)
        assert sequence not in sequences, f"{scenario.name} duplicates an earlier trajectory's path"
        sequences.add(sequence)

    assert len(sequences) == 20
