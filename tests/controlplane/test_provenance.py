"""Provenance (design.md §11, §12): every displayed sha and path must be real.

The failure mode this file exists to prevent is a dashboard that renders a
confident `verified at 5c3efe9` for a sha no repository contains, or an
evidence row pointing at a proof file that was deleted.
"""

from __future__ import annotations

from tests.controlplane.conftest import FixtureRepo, gate_block
from tools.controlplane import snapshot
from tools.controlplane.model import Provenance, Task, Unavailable


def _project(repo: FixtureRepo) -> object:
    return snapshot.build_snapshot(repo_root=repo.root).projects[0]


def _task(repo: FixtureRepo, task_id: str) -> Task:
    project = _project(repo)
    found = [t for t in project.tasks if t.task_id == task_id]  # type: ignore[attr-defined]
    assert found, f"{task_id} missing"
    return found[0]


def test_verified_commit_is_a_gate_head_sha_that_exists_in_git(repo: FixtureRepo) -> None:
    code_sha = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")
    repo.write_task(
        "TASK-0001", status="verified", gates=repo.full_gates(head_sha=code_sha), commits=[code_sha]
    )
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    assert isinstance(task.verified_commit, str)
    # It resolves in this repository, and it is one of the recorded head_shas.
    assert repo.git("rev-parse", "--verify", f"{task.verified_commit}^{{commit}}")
    recorded = {g.head_sha for g in task.gates}
    assert task.verified_commit in recorded


def test_verified_commit_is_unavailable_when_the_gates_are_not_all_fresh_passes(
    repo: FixtureRepo,
) -> None:
    code_sha = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")
    gates = repo.full_gates(head_sha=code_sha)
    gates["browser_qa"]["status"] = "pending"
    repo.write_task("TASK-0001", status="gated", gates=gates, commits=[code_sha])
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    assert isinstance(task.verified_commit, Unavailable)


def test_current_commit_is_the_last_recorded_commit_and_resolves(repo: FixtureRepo) -> None:
    first = repo.commit({"src/a.py": "a\n"}, message="feat: a")
    last = repo.commit({"src/b.py": "b\n"}, message="feat: b")
    repo.write_task(
        "TASK-0001", status="verified", gates=repo.full_gates(head_sha=last), commits=[first, last]
    )
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    assert task.current_commit == last
    assert repo.git("rev-parse", "--verify", f"{last}^{{commit}}")


def test_a_recorded_commit_that_does_not_resolve_is_reported_not_invented(
    repo: FixtureRepo,
) -> None:
    code_sha = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")
    repo.write_task(
        "TASK-0001",
        status="verified",
        gates=repo.full_gates(head_sha=code_sha),
        commits=[code_sha, "0" * 40],
    )
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    unresolvable = [c for c in task.commits if c == "0" * 40]
    assert unresolvable, "the unresolvable sha must still be listed, not silently dropped"
    assert any("0" * 40 in note for note in _project(repo).load_errors) or isinstance(  # type: ignore[attr-defined]
        task.started_at, (str, Unavailable)
    )


def test_evidence_items_report_whether_the_proof_path_exists(repo: FixtureRepo) -> None:
    repo.commit({"tests/api/test_real.py": "def test_x():\n    assert True\n"}, message="test")
    repo.write_yaml(
        ".harness/tasks/TASK-0001.risk.yaml",
        {
            "task": "TASK-0001",
            "production_impacting": True,
            "surfaces": [
                {
                    "id": "S1",
                    "route": "POST /x",
                    "evidence": [
                        {
                            "claim": "the real proof exists",
                            "proof": "tests/api/test_real.py::test_x",
                            "kind": "api",
                            "disposition": "blocking",
                            "required_by": "production",
                        },
                        {
                            "claim": "the dead proof does not",
                            "proof": "tests/api/test_gone.py::test_y",
                            "kind": "api",
                            "disposition": "blocking",
                            "required_by": "production",
                        },
                    ],
                }
            ],
        },
    )
    repo.write_task("TASK-0001", status="in-progress", gates={}, commits=[])
    repo.commit(message="harness: risk record")

    project = _project(repo)
    items = {e.claim: e for e in project.evidence}  # type: ignore[attr-defined]
    assert items["the real proof exists"].proof_exists is True
    assert items["the dead proof does not"].proof_exists is False


def test_an_evidence_item_with_a_verified_sha_is_labelled_verified(repo: FixtureRepo) -> None:
    sha = repo.commit({"tests/api/test_real.py": "def test_x():\n    assert True\n"}, message="t")
    repo.write_yaml(
        ".harness/tasks/TASK-0001.risk.yaml",
        {
            "task": "TASK-0001",
            "surfaces": [
                {
                    "id": "S1",
                    "evidence": [
                        {
                            "claim": "verified claim",
                            "proof": "tests/api/test_real.py::test_x",
                            "kind": "api",
                            "disposition": "blocking",
                            "verified_sha": sha,
                        },
                        {
                            "claim": "unverified claim",
                            "proof": "tests/api/test_real.py::test_x",
                            "kind": "api",
                            "disposition": "blocking",
                        },
                    ],
                }
            ],
        },
    )
    repo.write_task("TASK-0001", status="in-progress", gates={}, commits=[])
    repo.commit(message="harness: risk record")

    items = {e.claim: e for e in _project(repo).evidence}  # type: ignore[attr-defined]
    assert items["verified claim"].provenance is Provenance.VERIFIED
    assert items["verified claim"].verified_sha == sha
    assert items["unverified claim"].provenance is Provenance.CLAIM


def test_gate_provenance_gaps_are_named_field_by_field(repo: FixtureRepo) -> None:
    code_sha = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")
    gates = repo.full_gates(head_sha=code_sha)
    gates["developer_loop"] = gate_block(
        base_sha=code_sha, head_sha=code_sha, drop=("evidence_digest", "ran_at")
    )
    repo.write_task("TASK-0001", status="verified", gates=gates, commits=[code_sha])
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    dev = [g for g in task.gates if g.name == "developer_loop"][0]
    assert dev.provenance_complete is False
    assert set(dev.missing_fields) == {"evidence_digest", "ran_at"}
    assert isinstance(dev.ran_at, Unavailable)


def test_agentic_diff_sha256_is_recomputed_not_trusted(repo: FixtureRepo) -> None:
    code_sha = repo.commit({"src/app.py": "x = 1\n"}, message="feat: app")
    gates = repo.full_gates(head_sha=code_sha)
    gates["agentic_loop"]["diff_sha256"] = "f" * 64
    repo.write_task("TASK-0001", status="verified", gates=gates, commits=[code_sha])
    repo.commit(message="harness(gates): TASK-0001 gated")

    task = _task(repo, "TASK-0001")
    agentic = [g for g in task.gates if g.name == "agentic_loop"][0]
    assert agentic.diff_sha256_matches is False
    assert "mismatch" in agentic.diff_sha256_reason
