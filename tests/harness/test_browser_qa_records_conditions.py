"""A browser gate that records only "the suite passed" cannot see the
condition the suite ran under.

This is the gap behind the two defects that shipped this session and were
caught by a human, not by the harness:

  - Pagination hid the newest agent. The browser proof passed — against a
    freshly pruned 2-row table. The defect needs more rows than fit on a page,
    so the condition it lives in was destroyed before the proof ran.
  - Every spec created an agent and nothing deleted it. Row counts grew every
    run. Nothing in the ledger recorded a row count, so the growth was
    invisible to every gate that ever passed.

`browser_qa` currently records the command, its output, and a pass/fail
(`gate.py`'s `run_browser_qa`). Nothing records the STATE the run happened in.
An evidence block that carries the row counts before and after makes both
defects mechanically visible: an unchanged count proves fixtures cleaned up,
and a starting count proves whether the run exercised a realistic table or an
empty one.

The plan already called this out — `docs/phase2-plan.md` §6.3 warns that
evidence-gathering has to happen in one quiet sitting — but "what the database
held" was never part of what got written down.

Phase 2 creates far more rows than Phase 1 (sources, versions, jobs, chunks,
embeddings), so this is the phase where an unrecorded condition does the most
damage.
"""
from __future__ import annotations

from tools.harness import gate as gate_module


def _observer():
    return getattr(gate_module, "observe_conditions", None)


def test_gate_exposes_a_condition_observer() -> None:
    observer = _observer()
    assert observer is not None, (
        "gate.py defines no observe_conditions, so browser_qa evidence records that a suite "
        "passed without recording the state it passed against."
    )


def test_conditions_include_row_counts_for_the_tables_that_matter() -> None:
    """Not a fixed list: the tables come from the database, so a Phase 2 table
    is covered the day it is created rather than when someone remembers to add
    it here. That is the same enumerate-from-reality rule the invariants use."""
    observer = _observer()
    assert observer is not None, "gate.py defines no observe_conditions"

    conditions = observer()
    if conditions.get("available") is False:
        # No database reachable: must say so explicitly rather than reporting
        # an empty reading that looks like "zero rows".
        assert conditions.get("reason"), "unavailable conditions must carry a reason"
        return

    counts = conditions.get("row_counts")
    assert isinstance(counts, dict) and counts, (
        "conditions carry no row_counts; an empty reading is indistinguishable from a database "
        "with no rows, which is exactly the ambiguity this exists to remove"
    )
    assert "agents" in counts, f"expected the agents table among {sorted(counts)}"


def test_a_browser_gate_result_carries_before_and_after_conditions() -> None:
    """The shape the ledger needs: what the database held going in, and coming
    out. The difference is the leak check; the starting value is the
    realistic-conditions check."""
    result = gate_module.run_browser_qa(dry_run=True)

    assert hasattr(result, "conditions"), (
        "GateResult has no conditions field, so browser_qa evidence cannot record the state "
        "the run happened in"
    )


def test_unavailable_conditions_are_never_reported_as_zero() -> None:
    """A database that cannot be reached must not read as an empty one. Silent
    zeros are how 'nothing leaked' and 'nothing was measured' become
    indistinguishable."""
    observer = _observer()
    assert observer is not None, "gate.py defines no observe_conditions"

    conditions = observer(database_url="postgresql://nobody@127.0.0.1:1/nonexistent")

    assert conditions.get("available") is False
    assert conditions.get("reason")
    assert not conditions.get("row_counts")


def test_this_project_is_database_backed_so_the_rule_applies_here() -> None:
    """The conditions requirement is scoped to projects that HAVE conditions:
    a compose file declaring a postgres service. A repository with no database
    (including the throwaway repos test_gate_fail_closed.py builds) has no row
    counts to record, and demanding them there would refuse evidence that
    cannot exist rather than evidence that was not gathered.

    This asserts the scoping is not so narrow that it exempts THIS repository,
    which is the one place it has to bite."""
    scoped = getattr(gate_module, "_project_is_database_backed", None)
    assert scoped is not None, "gate.py defines no _project_is_database_backed"

    assert scoped() is True, (
        "this repository declares a postgres service in docker-compose.yml, so browser_qa "
        "evidence here must record row counts; if this is False the rule is silently exempting "
        "the project it was written for"
    )


# --- the conditions gate recreated D5, in the code added to prevent D5-shaped
# --- problems ------------------------------------------------------------
#
# `_compose_database_url()` read POSTGRES_PORT from bare os.environ. The
# repo-root `.env` — the file docker-compose.yml interpolates, and the file
# `e2e/playwright.config.ts` was fixed THIS SESSION to load — was ignored.
#
# Reproduced in a shell with neither POSTGRES_PORT nor DATABASE_URL exported,
# which is the default state on this machine:
#
#     _compose_database_url() -> ...@localhost:5432/...   (wrong; 55432 is real)
#     observe_conditions()    -> available: False
#
# Walk that through _write_results: a browser_qa run that PASSED gets
# downgraded to fail, because its conditions could not be observed. So the
# code added to make browser evidence more trustworthy would have made every
# cold-start gate run report a false failure.
#
# Worse than the original D5 in kind, not just in place: D5 made infra tests
# SKIP, loudly, with a banner. This records a gate that ran and passed as
# failed, which is a stronger and more confusing false signal.

def test_the_compose_dsn_reads_the_same_env_file_docker_compose_does(monkeypatch) -> None:
    """One file configures the stack and everything that talks to it. The e2e
    side already does this; the Python side must too, or a developer who never
    exports POSTGRES_PORT gets a gate that fails for a reason unrelated to
    their code."""
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    builder = getattr(gate_module, "_compose_database_url", None)
    assert builder is not None, "gate.py defines no _compose_database_url"

    dsn = builder()

    env_file = gate_module.REPO_ROOT / ".env"
    if not env_file.exists():
        import pytest

        pytest.skip("no repo-root .env on this machine; nothing to read a port from")

    expected_port = None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("POSTGRES_PORT="):
            expected_port = line.split("=", 1)[1].strip()
    if expected_port is None:
        import pytest

        pytest.skip(".env declares no POSTGRES_PORT")

    assert f":{expected_port}/" in dsn, (
        f"the compose DSN is {dsn!r}, ignoring POSTGRES_PORT={expected_port} from the repo-root "
        ".env — the same file docker-compose.yml interpolates and playwright.config.ts loads. "
        "A gate run without that variable exported by hand would observe no conditions and "
        "downgrade a genuine pass to fail."
    )


def test_an_explicit_environment_variable_still_wins(monkeypatch) -> None:
    """The .env is a default, not an override. Someone pointing at a different
    database for one run must not be silently redirected back."""
    monkeypatch.setenv("POSTGRES_PORT", "15999")

    dsn = gate_module._compose_database_url()

    assert ":15999/" in dsn
