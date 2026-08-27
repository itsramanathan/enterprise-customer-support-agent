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
# `_compose_database_url()` used to read POSTGRES_PORT from bare os.environ,
# ignoring the repo-root `.env` docker-compose.yml interpolates. Reproduced in
# a shell with neither POSTGRES_PORT nor DATABASE_URL exported, which is the
# default state on this machine:
#
#     _compose_database_url() -> ...@localhost:5432/...   (wrong; 55432 is real)
#     observe_conditions()    -> available: False
#
# Walk that through _write_results: a browser_qa run that PASSED gets
# downgraded to fail, because its conditions could not be observed. So the
# code added to make browser evidence more trustworthy would have made every
# cold-start gate run report a false failure — worse than the original D5 in
# kind, not just in place: D5 made infra tests SKIP, loudly, with a banner.
# This recorded a gate that ran and passed as failed, a stronger and more
# confusing false signal.
#
# Fix 08 closed this by deleting `_compose_database_url`/`_env_file_value`
# from this file entirely: `observe_conditions` now resolves the DSN through
# `enterprise_support_agent.api.config.Settings`, the one place the
# constructor-arg -> env -> repo-root .env -> compose-defaults precedence
# lives. The two tests that used to live here (".env read the same as
# docker-compose.yml", "an explicit env var still wins") are now
# `tests/api/test_config_resolution.py`'s job — they test `Settings`
# directly rather than a second copy of its logic in this file.


# --------------------------------------------------------------------------
# Fix 12 (docs/harness-fixes/12-behaviour-tests.md) — the downgrade itself,
# end to end. Everything above tests `observe_conditions` and
# `_project_is_database_backed` in isolation; nothing until now ran the
# actual "a browser_qa PASS with unavailable conditions gets written to the
# ledger as fail" behaviour `_write_results` implements (the comment block
# right above even narrates the incident it caused once, in fix 08) — that
# guarantee lived only as a comment and the fix 08 postmortem's prose. This
# exercises `_write_results` for real against a throwaway git repo + task
# file, with `run_browser_qa`'s own dependencies (`_run`, `observe_conditions`)
# stubbed so the test is hermetic (no live Playwright, no live Postgres) and
# fast.
# --------------------------------------------------------------------------

import subprocess
from pathlib import Path

import yaml


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(path: Path) -> None:
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str) -> None:
    _git(["add", "."], path)
    _git(["commit", "-q", "-m", message], path)


def _write_task(tasks_dir: Path, task_id: str) -> None:
    task = {
        "id": task_id,
        "agent": "implementer-agent",
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "updated_at": "1970-01-01T00:00:00Z",
    }
    (tasks_dir / f"{task_id}.yaml").write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")


def _setup_repo(tmp_path, monkeypatch):
    """A minimal throwaway repo with a compose file (so
    `_project_is_database_backed()` is true, the same rule
    `test_this_project_is_database_backed_so_the_rule_applies_here` proves
    is not vacuously narrow) and one pending task."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "docker-compose.yml").write_text("services:\n  postgres:\n    image: postgres\n", encoding="utf-8")
    (repo / "e2e").mkdir()
    (repo / "e2e" / ".keep").write_text("", encoding="utf-8")
    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9999"
    _write_task(tasks_dir, task_id)
    _commit_all(repo, "init")

    monkeypatch.setattr(gate_module, "REPO_ROOT", repo)
    monkeypatch.setattr(gate_module, "TASKS_DIR", tasks_dir)
    return repo, tasks_dir, task_id


def _run_browser_qa_stubbed(monkeypatch, *, playwright_returncode: int, conditions_available: bool) -> None:
    """Stubs exactly what `run_browser_qa` calls externally — `_run` (the
    Playwright subprocess) and `observe_conditions` (Postgres) — so
    `run_browser_qa` itself runs for real and its `GateResult` (status,
    conditions) is genuine, not hand-built."""
    monkeypatch.setattr(
        gate_module, "_run", lambda cmd, cwd, env=None: (playwright_returncode, "ok" if playwright_returncode == 0 else "fail")
    )
    reading = (
        {"available": True, "row_counts": {"agents": 2}, "fingerprint": "x"}
        if conditions_available
        else {"available": False, "reason": "could not reach test DSN", "row_counts": {}}
    )
    monkeypatch.setattr(gate_module, "observe_conditions", lambda *a, **k: reading)


def test_a_browser_qa_pass_with_unavailable_conditions_is_written_to_the_ledger_as_fail(
    tmp_path, monkeypatch
) -> None:
    repo, tasks_dir, task_id = _setup_repo(tmp_path, monkeypatch)
    _run_browser_qa_stubbed(monkeypatch, playwright_returncode=0, conditions_available=False)

    gate_module.run_gates_for_task(task_id, dry_run=False, tasks_dir=tasks_dir)

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    browser_qa = written["gates"]["browser_qa"]
    assert browser_qa["status"] == "fail", (
        "Playwright passed (returncode 0) but conditions were unavailable — the ledger must "
        f"record fail, not the raw pass; got {browser_qa['status']!r}"
    )
    assert "DOWNGRADED" in browser_qa["evidence"]


def test_a_browser_qa_pass_with_available_conditions_is_written_to_the_ledger_as_pass(
    tmp_path, monkeypatch
) -> None:
    """The sibling case, proving the downgrade is conditional, not a
    blanket override — a real pass with observed conditions must still
    read as pass."""
    repo, tasks_dir, task_id = _setup_repo(tmp_path, monkeypatch)
    _run_browser_qa_stubbed(monkeypatch, playwright_returncode=0, conditions_available=True)

    gate_module.run_gates_for_task(task_id, dry_run=False, tasks_dir=tasks_dir)

    written = yaml.safe_load((tasks_dir / f"{task_id}.yaml").read_text(encoding="utf-8"))
    browser_qa = written["gates"]["browser_qa"]
    assert browser_qa["status"] == "pass"
    assert "DOWNGRADED" not in browser_qa["evidence"]
