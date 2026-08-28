"""TASK-0006 (P2-033) reproduction + fix, gate.py's half of the handoff.

REPRODUCTION (risk claim 3 / T6-1): before this fix, `run_browser_qa`
passed the Playwright subprocess a bare `{**os.environ, "E2E_RUN_ID":
run_id}` — no `E2E_DATABASE_URL`. The subprocess (via `e2e/fixtures.ts`)
then re-derived its own DSN from ambient `DATABASE_URL`/`POSTGRES_PORT`,
independently of whatever `gate.py`'s own `Settings()` resolved for
`observe_conditions()`. `test_run_browser_qa_hands_off_its_own_resolved_dsn_explicitly`
pins the fix directly: gate.py's subprocess env must carry the SAME DSN
`Settings()` itself resolved, not leave the subprocess to guess.

Confirmed live (not reproduced here, since it needs a second real
Postgres): pointing `e2e`'s own preflight at a reachable-but-different
instance — a decoy Postgres, same user/password/db/`agents` table shape,
on a different port — makes `global-setup.ts` print "connected to
localhost:<decoy-port>/support_agent#<fingerprint>" and the WHOLE suite
pass green, while never touching the API's real database. That is the
P2-033 shape ("unreachable [the operator's intended] database supplied,
browser startup still succeeded [against the wrong one]"): a REACHABLE,
schema-shaped, WRONG instance is exactly what a connectivity+table check
cannot catch and an instance-identity check can. See
`e2e/tests/environment-identity.spec.ts` for the live e2e-side proof and
`.harness/tasks/TASK-0006.risk.yaml` claim 3.

The tests below are the gate.py-side unit proof (in-process,
`_run`/`observe_conditions`/`_resolve_database_identity` stubbed — no live
browser, no live database) that gate.py itself now resolves once and
hands off explicitly, closing its half of the class of defect.
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.api.config import Settings
from tools.harness import gate as gate_module


def _stub_infra(monkeypatch: pytest.MonkeyPatch, *, identity: str | None = "abc123") -> dict[str, object]:
    captured: dict[str, object] = {}

    def fake_run(cmd, cwd, env=None):  # type: ignore[no-untyped-def]
        captured["cmd"] = cmd
        captured["env"] = env
        return 0, "ok"

    async def fake_identity(dsn: str) -> str | None:
        captured["identity_dsn"] = dsn
        return identity

    monkeypatch.setattr(gate_module, "_run", fake_run)
    monkeypatch.setattr(
        gate_module,
        "observe_conditions",
        lambda *a, **k: {"available": True, "row_counts": {}, "fingerprint": "x"},
    )
    monkeypatch.setattr(gate_module, "_resolve_database_identity", fake_identity)
    return captured


def test_run_browser_qa_hands_off_its_own_resolved_dsn_explicitly(monkeypatch: pytest.MonkeyPatch) -> None:
    """The core fix: the subprocess must receive the SAME DSN `Settings()`
    itself resolved (level 1 in fixtures.ts's precedence), rather than
    re-deriving one from ambient os.environ with its own precedence.
    Before the fix, subprocess_env carried no E2E_DATABASE_URL key at all
    — this assertion is what fails against that code."""
    captured = _stub_infra(monkeypatch)

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.status == "pass"
    env = captured.get("env")
    assert isinstance(env, dict)
    expected_dsn = Settings().database_url
    assert expected_dsn is not None
    assert env.get("E2E_DATABASE_URL") == expected_dsn, (
        "gate.py did not hand the Playwright subprocess the DSN it resolved through Settings() "
        "— the subprocess would re-derive its own from ambient env instead, which is exactly "
        "the class of defect TASK-0006 closes (see .harness/tasks/TASK-0006.analysis.yaml)"
    )


def test_run_browser_qa_hands_off_the_identity_it_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _stub_infra(monkeypatch, identity="cafef00dfeedface")

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.status == "pass"
    env = captured.get("env")
    assert isinstance(env, dict)
    assert env.get("E2E_DATABASE_IDENTITY") == "cafef00dfeedface", (
        "gate.py did not hand the Playwright subprocess the database identity it computed — "
        "the subprocess cannot then cross-check its own connection against gate.py's without "
        "re-deriving one itself"
    )


def test_run_browser_qa_identity_is_computed_from_the_same_resolved_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _stub_infra(monkeypatch)

    gate_module.run_browser_qa(dry_run=False)

    expected_dsn = Settings().database_url
    assert captured.get("identity_dsn") == expected_dsn, (
        "gate.py computed the database identity from a different DSN than the one it resolved "
        "for E2E_DATABASE_URL — the two must agree by construction, not by coincidence"
    )


def test_run_browser_qa_omits_identity_key_when_it_could_not_be_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unresolvable identity (unreachable DB, permission denied) must
    never be papered over with a fallback value — it is simply absent, and
    the suite's own preflight is what refuses the run."""
    captured = _stub_infra(monkeypatch, identity=None)

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.status == "pass"
    env = captured.get("env")
    assert isinstance(env, dict)
    assert "E2E_DATABASE_IDENTITY" not in env, (
        "gate.py set E2E_DATABASE_IDENTITY even though the identity could not be resolved — "
        "this must never be a fallback/guessed value"
    )


def test_run_browser_qa_records_the_resolved_identity_in_conditions(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_infra(monkeypatch, identity="0123456789abcdef")

    result = gate_module.run_browser_qa(dry_run=False)

    assert result.conditions.get("database_identity") == "0123456789abcdef", (
        "browser_qa's evidence block does not record the database identity gate.py resolved and "
        "handed off — a reviewer reading the ledger cannot see what instance this run targeted"
    )


def test_dry_run_never_touches_the_network_for_identity_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dry run must stay a preview: it must not attempt a real database
    connection to resolve an identity it will never use."""
    called = False

    async def _should_not_be_called(dsn: str) -> str | None:
        nonlocal called
        called = True
        return "unexpected"

    monkeypatch.setattr(gate_module, "_resolve_database_identity", _should_not_be_called)
    monkeypatch.setattr(gate_module, "REPO_ROOT", gate_module.REPO_ROOT)  # no-op, keeps e2e/ real

    gate_module.run_browser_qa(dry_run=True)

    assert not called, "run_browser_qa resolved a database identity during a --dry-run"
