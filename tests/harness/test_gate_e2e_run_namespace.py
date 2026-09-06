"""Fix 11 (docs/harness-fixes/11-browser-state-ownership.md), gate.py's
half: `E2E_RUN_ID` must agree between gate.py (the process that launches
Playwright) and `e2e/fixtures.ts` (the process that names agents) — the
whole point of the per-run namespace is that a sweep can tell "this run's
agents" from "some other run's agents" apart, which only works if both
sides use the SAME id. gate.py sets it explicitly rather than letting the
Playwright process invent its own, and records it (plus the API base URL)
in `conditions` so the evidence block can say what run's rows it swept.

These are unit tests against gate.py's own helpers — no live Playwright
run, no live database — so `_run` and `observe_conditions` are monkeypatched
out. See tests/harness/test_browser_qa_records_conditions.py for the
existing real-infra conditions tests this doesn't duplicate.
"""
from __future__ import annotations

import re

import pytest

from tools.harness import gate as gate_module


def test_e2e_run_id_respects_an_explicit_environment_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("E2E_RUN_ID", "deadbeef")
    assert gate_module._e2e_run_id() == "deadbeef"


def test_e2e_run_id_generates_eight_hex_characters_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("E2E_RUN_ID", raising=False)
    run_id = gate_module._e2e_run_id()
    assert re.fullmatch(r"[0-9a-f]{8}", run_id), f"expected 8 lowercase hex chars, got {run_id!r}"


def test_run_browser_qa_passes_e2e_run_id_to_the_playwright_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """gate.py must not let the Playwright process invent its own run id —
    otherwise fixtures.ts's namespace and gate.py's recorded conditions
    would disagree about what this run is called."""
    monkeypatch.setenv("E2E_RUN_ID", "cafef00d")
    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], cwd, env=None):  # type: ignore[no-untyped-def]
        captured["cmd"] = cmd
        captured["env"] = env
        return 0, "ok"

    monkeypatch.setattr(gate_module, "_run", fake_run)
    monkeypatch.setattr(
        gate_module,
        "observe_conditions",
        lambda *a, **k: {"available": True, "row_counts": {}, "fingerprint": "x"},
    )
    # TASK-0006: run_browser_qa now also resolves a database identity over a
    # real connection. Stubbed here (as _run/observe_conditions already are)
    # so this stays an offline unit test — the real query is proven in
    # tests/harness/test_gate_browser_env_handoff.py and
    # tests/api/test_ready_database_identity.py's infra test.
    async def _fake_identity(dsn: str) -> str:
        return "deadbeefcafef00d"

    monkeypatch.setattr(gate_module, "_resolve_database_identity", _fake_identity)

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.status == "pass"
    env = captured.get("env")
    assert isinstance(env, dict), "run_browser_qa did not pass a dict env to the Playwright subprocess"
    assert env.get("E2E_RUN_ID") == "cafef00d", (
        "the Playwright subprocess's E2E_RUN_ID does not match the run id gate.py itself is "
        "using — fixtures.ts would then invent its own, and the namespace would not agree with "
        "what gate.py records."
    )


def test_run_browser_qa_records_run_id_and_api_base_url_in_conditions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("E2E_RUN_ID", "abc12345")
    monkeypatch.setenv("E2E_API_BASE_URL", "http://localhost:8000")
    monkeypatch.setattr(gate_module, "_run", lambda cmd, cwd, env=None: (0, "ok"))
    monkeypatch.setattr(
        gate_module,
        "observe_conditions",
        lambda *a, **k: {"available": True, "row_counts": {}, "fingerprint": "x"},
    )
    # TASK-0006: run_browser_qa now also resolves a database identity over a
    # real connection. Stubbed here (as _run/observe_conditions already are)
    # so this stays an offline unit test — the real query is proven in
    # tests/harness/test_gate_browser_env_handoff.py and
    # tests/api/test_ready_database_identity.py's infra test.
    async def _fake_identity(dsn: str) -> str:
        return "deadbeefcafef00d"

    monkeypatch.setattr(gate_module, "_resolve_database_identity", _fake_identity)

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.conditions.get("run_id") == "abc12345", (
        "browser_qa's conditions do not record the E2E_RUN_ID it launched Playwright with — the "
        "evidence block cannot say what run's rows a sweep is scoped to."
    )
    assert result.conditions.get("api_base_url") == "http://localhost:8000", (
        "browser_qa's conditions do not record the API base URL the run used."
    )


def test_dry_run_evidence_still_names_the_run_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even a dry run should show what run id WOULD be used, so `--dry-run`
    output is a faithful preview of what a real run records."""
    monkeypatch.setenv("E2E_RUN_ID", "faceb00c")

    result = gate_module.run_browser_qa(dry_run=True)

    assert "faceb00c" in result.evidence
