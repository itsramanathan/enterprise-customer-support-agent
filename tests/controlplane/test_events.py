"""The event read-model (design.md §5) — derived from git, deterministic.

v1 has no event writer: the stream is reconstructed from git history plus the
ledger. That makes determinism the property worth testing hardest — the same
repository must produce byte-identical event ids and ordering on every run, or
nothing downstream (filters, run timelines, "what changed since") can be
trusted.
"""

from __future__ import annotations

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import snapshot
from tools.controlplane.model import Event, Provenance, Unavailable


def _events(repo: FixtureRepo) -> tuple[Event, ...]:
    return snapshot.build_snapshot(repo_root=repo.root).projects[0].events


def _history_fixture(repo: FixtureRepo) -> dict[str, str]:
    """A task that walks proposed -> in-progress -> verified across commits."""
    shas: dict[str, str] = {}
    repo.write_task("TASK-0001", status="proposed", gates={}, commits=[])
    shas["created"] = repo.commit(message="harness: propose TASK-0001")

    shas["code"] = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")

    repo.write_task("TASK-0001", status="in-progress", gates={}, commits=[shas["code"]])
    shas["in_progress"] = repo.commit(message="harness: TASK-0001 in progress")

    repo.write_task(
        "TASK-0001",
        status="verified",
        gates=repo.full_gates(head_sha=shas["code"]),
        commits=[shas["code"]],
    )
    shas["gated"] = repo.commit(message="harness(gates): TASK-0001 gated")
    return shas


def test_the_event_list_is_deterministic_across_two_runs(repo: FixtureRepo) -> None:
    _history_fixture(repo)
    first = _events(repo)
    second = _events(repo)
    assert first == second
    assert [e.event_id for e in first] == [e.event_id for e in second]


def test_event_ids_are_unique(repo: FixtureRepo) -> None:
    _history_fixture(repo)
    ids = [e.event_id for e in _events(repo)]
    assert len(ids) == len(set(ids))


def test_events_are_sorted_by_timestamp(repo: FixtureRepo) -> None:
    _history_fixture(repo)
    stamps = [e.timestamp for e in _events(repo) if isinstance(e.timestamp, str)]
    assert stamps == sorted(stamps)


def test_task_created_comes_from_the_commit_that_added_the_record(repo: FixtureRepo) -> None:
    shas = _history_fixture(repo)
    created = [e for e in _events(repo) if e.event_type == "task.created"]
    assert len(created) == 1
    assert created[0].commit_sha == shas["created"]
    assert created[0].task_id == "TASK-0001"
    assert created[0].provenance_kind is Provenance.OBSERVED
    assert created[0].payload["status"] == "proposed"


def test_status_changes_are_reconstructed_from_the_records_git_history(
    repo: FixtureRepo,
) -> None:
    shas = _history_fixture(repo)
    changes = [e for e in _events(repo) if e.event_type == "task.status_changed"]
    pairs = [(e.payload["from"], e.payload["to"]) for e in changes]
    assert ("proposed", "in-progress") in pairs
    assert ("in-progress", "verified") in pairs
    by_to = {e.payload["to"]: e for e in changes}
    assert by_to["in-progress"].commit_sha == shas["in_progress"]
    assert by_to["verified"].commit_sha == shas["gated"]


def test_an_illegal_ledger_transition_is_flagged_as_an_observation(
    repo: FixtureRepo,
) -> None:
    repo.write_task("TASK-0002", status="proposed", gates={}, commits=[])
    repo.commit(message="harness: propose TASK-0002")
    # proposed -> complete skips every intermediate state: PLANNED cannot
    # legally reach SHIPPED/VERIFIED in one step.
    repo.write_task("TASK-0002", status="complete", gates={}, commits=[])
    repo.commit(message="harness: TASK-0002 jumped straight to complete")

    changes = [
        e
        for e in _events(repo)
        if e.event_type == "task.status_changed" and e.task_id == "TASK-0002"
    ]
    assert changes
    assert any(e.payload.get("illegal_transition") is True for e in changes)


def test_commit_created_events_carry_files_changed_and_subject(repo: FixtureRepo) -> None:
    shas = _history_fixture(repo)
    commits = [e for e in _events(repo) if e.event_type == "commit.created"]
    by_sha = {e.commit_sha: e for e in commits}
    assert shas["code"] in by_sha
    event = by_sha[shas["code"]]
    assert event.payload["files"] == ["src/app.py"]
    assert event.payload["subject"] == "feat: app"
    assert event.payload["author"] == "fixture-agent"
    assert event.provenance_kind is Provenance.OBSERVED


def test_a_passing_gate_emits_verification_passed_with_claim_provenance(
    repo: FixtureRepo,
) -> None:
    _history_fixture(repo)
    passed = [e for e in _events(repo) if e.event_type == "verification.passed"]
    assert {e.payload["gate"] for e in passed} == {"developer_loop", "browser_qa"}
    # ran_at is a field a tool wrote; the control plane cannot re-verify a
    # timestamp, so it is a claim, not an observation.
    assert all(e.provenance_kind is Provenance.CLAIM for e in passed)


def test_the_agentic_gate_emits_an_audit_event_not_a_verification_event(
    repo: FixtureRepo,
) -> None:
    _history_fixture(repo)
    audits = [e for e in _events(repo) if e.event_type.startswith("audit.")]
    assert len(audits) == 1
    assert audits[0].event_type == "audit.passed"
    assert audits[0].payload["reviewer"] == "fixture-reviewer"
    assert audits[0].payload["diff_sha256_matches"] is True


def test_a_stale_gate_emits_verification_staled_dated_by_the_offending_commit(
    repo: FixtureRepo,
) -> None:
    _history_fixture(repo)
    offending = repo.commit({"src/other.py": "y = 2\n"}, message="feat: other")
    staled = [e for e in _events(repo) if e.event_type == "verification.staled"]
    assert staled
    assert all(e.payload["offending_commit"] == offending for e in staled)
    assert all(e.payload["offending_path"] == "src/other.py" for e in staled)
    assert all(e.provenance_kind is Provenance.OBSERVED for e in staled)


def test_a_failing_gate_emits_verification_failed_with_its_reason_code(
    repo: FixtureRepo,
) -> None:
    sha = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")
    gates = repo.full_gates(head_sha=sha)
    gates["developer_loop"]["status"] = "fail"
    gates["developer_loop"]["reason_code"] = "proof_failed"
    repo.write_task("TASK-0001", status="gated", gates=gates, commits=[sha])
    repo.commit(message="harness(gates): TASK-0001 gated")

    failed = [e for e in _events(repo) if e.event_type == "verification.failed"]
    assert len(failed) == 1
    assert failed[0].payload["reason_code"] == "proof_failed"


def test_checkpoint_entries_become_events(repo: FixtureRepo) -> None:
    (repo.root / ".harness" / "checkpoints.md").write_text(
        "## 2026-08-20 — first checkpoint\n\nsomething happened\n"
        "## 2026-08-22 — second checkpoint\n\nsomething else\n",
        encoding="utf-8",
    )
    repo.write_task("TASK-0001", status="proposed", gates={}, commits=[])
    repo.commit(message="harness: checkpoints")

    checkpoints = [e for e in _events(repo) if e.event_type == "checkpoint"]
    assert len(checkpoints) == 2
    assert checkpoints[0].timestamp == "2026-08-20"
    assert "first checkpoint" in checkpoints[0].payload["text"]


def test_agent_spawned_events_are_deliberately_absent(repo: FixtureRepo) -> None:
    _history_fixture(repo)
    types = {e.event_type for e in _events(repo)}
    assert "agent.spawned" not in types
    assert "agent.finished" not in types


def test_runs_are_one_per_task_and_span_first_to_last_event(repo: FixtureRepo) -> None:
    _history_fixture(repo)
    project = snapshot.build_snapshot(repo_root=repo.root).projects[0]
    assert [r.run_id for r in project.runs] == ["TASK-0001"]
    run = project.runs[0]
    assert run.task_id == "TASK-0001"
    assert not isinstance(run.started_at, Unavailable)
    assert run.event_ids
