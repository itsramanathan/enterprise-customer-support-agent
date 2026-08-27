"""Offline tests for tools/harness/retrieve.py against fixture YAML in tmp_path.

Never touches the real .harness/ store, so these don't break when the real
memories change.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from tools.harness import retrieve


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _make_experience(
    harness_dir: Path,
    exp_id: str,
    *,
    files: list[str],
    when: list[str],
    state: str,
    stale: bool = False,
) -> None:
    data: dict[str, object] = {
        "id": exp_id,
        "scope": {"repo": "test", "area": "test-area", "files": files},
        "trigger": {"when": when},
        "mistake": "something went wrong",
        "root_cause": "a cause",
        "correct_rule": f"the rule for {exp_id}",
        "required_check": f"the check for {exp_id}",
        "confidence": "high",
        "state": state,
    }
    if stale:
        data["stale"] = True
        data["stale_reason"] = "flagged by check.py"
    _write_yaml(harness_dir / "learned" / "experiences" / f"{exp_id}.yaml", data)


def _make_invariant(
    harness_dir: Path,
    inv_id: str,
    *,
    derived_from: list[str],
    state: str,
    severity: str = "critical",
    proof_status: str = "passing",
) -> None:
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {
            "id": inv_id,
            "statement": f"statement for {inv_id}",
            "severity": severity,
            "derived_from": derived_from,
            "proof_status": proof_status,
            "state": state,
        },
    )


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _init_scripted_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-q")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")


def test_retrieval_matches_on_directory_prefix(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0001",
        files=["frontend/src/lib/auth/session.ts"],
        when=["about to touch auth"],
        state="ACTIVE",
    )

    result = retrieve.retrieve(
        harness_dir,
        predicted_files=["frontend/src/lib/auth/session.ts"],
        title="",
        contracts_touched=[],
    )

    assert len(result.hits) == 1
    assert result.hits[0].id == "EXP-0001"
    assert any("path overlap" in r for r in result.hits[0].reasons)


def test_retrieval_excludes_non_active_entries(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0002",
        files=["frontend/src/lib/auth/session.ts"],
        when=[],
        state="SUPERSEDED",
    )
    _make_invariant(harness_dir, "INV-0001", derived_from=["EXP-0002"], state="STALE")

    result = retrieve.retrieve(
        harness_dir,
        predicted_files=["frontend/src/lib/auth/session.ts"],
        title="",
        contracts_touched=[],
    )

    assert result.hits == []


def test_retrieval_includes_invariant_derived_from_matched_experience(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0003",
        files=["docker-compose.yml"],
        when=["editing a shared config file"],
        state="ACTIVE",
    )
    _make_invariant(harness_dir, "INV-0002", derived_from=["EXP-0003"], state="ACTIVE")

    result = retrieve.retrieve(
        harness_dir, predicted_files=["docker-compose.yml"], title="", contracts_touched=[]
    )

    ids = {h.id for h in result.hits}
    assert ids == {"EXP-0003", "INV-0002"}


def test_retrieval_finds_process_incidents_with_no_scoped_files(tmp_path: Path) -> None:
    """EXP-0003/EXP-0004-shaped records: scope.files == [] (process incidents,
    not tied to any file) must still surface via trigger.when keyword overlap,
    and must not raise on the empty scope.files list during path matching."""
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0005",
        files=[],
        when=["multiple agents editing the same shared config file"],
        state="ACTIVE",
    )

    result = retrieve.retrieve(
        harness_dir,
        predicted_files=["docker-compose.yml"],
        title="agents shared config coordination",
        contracts_touched=[],
    )

    assert len(result.hits) == 1
    assert result.hits[0].id == "EXP-0005"
    assert any("keyword overlap" in r for r in result.hits[0].reasons)
    assert not any("path overlap" in r for r in result.hits[0].reasons)


def test_retrieval_reports_honestly_when_nothing_matches(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0004",
        files=["backend/unrelated/module.py"],
        when=["something unrelated"],
        state="ACTIVE",
    )

    result = retrieve.retrieve(
        harness_dir, predicted_files=["frontend/other/file.ts"], title="", contracts_touched=[]
    )
    report = retrieve.format_report("## Retrieved memory for --files", result)

    assert result.hits == []
    assert "No experiences or invariants matched" in report


def test_critical_invariant_prints_unconditionally_with_zero_matches(tmp_path: Path) -> None:
    """A critical invariant must surface even when nothing about the task's
    predicted_files/title/contracts_touched matches its derived_from chain —
    the whole point of M6's D7 fix: enforcement of critical rules cannot
    depend on retrieval happening to notice a similarity."""
    harness_dir = tmp_path / ".harness"
    _make_invariant(harness_dir, "INV-CRIT-0001", derived_from=["EXP-NONEXISTENT"], state="ACTIVE")

    result = retrieve.retrieve(
        harness_dir,
        predicted_files=["totally/unrelated/path.py"],
        title="nothing relevant here",
        contracts_touched=[],
    )

    assert result.hits == []
    critical_ids = {h.id for h in result.critical}
    assert "INV-CRIT-0001" in critical_ids

    report = retrieve.format_report("## header", result)
    assert "CRITICAL" in report
    assert "INV-CRIT-0001" in report


def test_critical_but_non_active_invariant_does_not_print(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_invariant(harness_dir, "INV-CRIT-0002", derived_from=[], state="SUPERSEDED")

    result = retrieve.retrieve(harness_dir, predicted_files=[], title="", contracts_touched=[])

    assert result.critical == []


def test_stale_flagged_record_withheld_and_listed(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-STALE-0001",
        files=["backend/app/routes/publish.py"],
        when=["publishing a route"],
        state="ACTIVE",
        stale=True,
    )

    result = retrieve.retrieve(
        harness_dir,
        predicted_files=["backend/app/routes/publish.py"],
        title="",
        contracts_touched=[],
    )

    assert result.hits == []
    withheld_ids = {w.id for w in result.withheld}
    assert "EXP-STALE-0001" in withheld_ids
    withheld = next(w for w in result.withheld if w.id == "EXP-STALE-0001")
    assert withheld.reason

    report = retrieve.format_report("## header", result)
    assert "stale memory withheld" in report.lower()
    assert "EXP-STALE-0001" in report


def test_broken_proof_status_invariant_withheld_even_if_critical(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_invariant(
        harness_dir,
        "INV-BROKEN-0001",
        derived_from=[],
        state="ACTIVE",
        severity="critical",
        proof_status="broken",
    )

    result = retrieve.retrieve(harness_dir, predicted_files=[], title="", contracts_touched=[])

    assert result.critical == []
    withheld_ids = {w.id for w in result.withheld}
    assert "INV-BROKEN-0001" in withheld_ids


def test_blocked_proof_status_invariant_withheld_even_if_critical(tmp_path: Path) -> None:
    """Fix 05b: check.py (fix 05) can now stamp `proof_status: blocked` —
    the environment a proof depends on was unavailable, not that the proof
    itself is broken. Either way, an unproven claim is not evidence, so
    retrieval must withhold it exactly like `broken` — the original bug
    this whole withholding mechanism exists to prevent (a dead invariant
    surfacing unnoticed) does not care WHY the proof went unproven."""
    harness_dir = tmp_path / ".harness"
    _make_invariant(
        harness_dir,
        "INV-BLOCKED-0001",
        derived_from=[],
        state="ACTIVE",
        severity="critical",
        proof_status="blocked",
    )

    result = retrieve.retrieve(harness_dir, predicted_files=[], title="", contracts_touched=[])

    assert result.critical == []
    withheld_ids = {w.id for w in result.withheld}
    assert "INV-BLOCKED-0001" in withheld_ids


def test_pending_proof_status_invariant_withheld() -> None:
    """Fix 05b: the withholding rule is `proof_status not in (None,
    "passing")`, not an enumerated list of known-bad values — any status a
    future stamp introduces (kickoff.py already documents `pending` as an
    UNENFORCED marker) reads as unproven until it names itself `passing`,
    not the other way around."""
    from tools.harness.retrieve import _is_stale

    stale, reason = _is_stale({"proof_status": "pending"})
    assert stale is True
    assert reason is not None


def test_diff_mode_surfaces_unpredicted_touched_file(tmp_path: Path) -> None:
    """Retrieval against the actual diff must catch a record matched only by
    a file that was touched but never predicted — the exact D8 gap: Phase 1
    expanded into docker-compose.yml/errors.py/etc with no re-scoped
    retrieval."""
    repo = tmp_path / "repo"
    _init_scripted_repo(repo)

    (repo / "backend").mkdir(parents=True, exist_ok=True)
    (repo / "backend" / "errors.py").write_text("# original\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "base")
    base_sha = _run_git(repo, "rev-parse", "HEAD")

    (repo / "backend" / "errors.py").write_text("# changed\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "touch errors.py")
    head_sha = _run_git(repo, "rev-parse", "HEAD")

    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-ERRORS-0001",
        files=["backend/errors.py"],
        when=["editing error handling"],
        state="ACTIVE",
    )

    result = retrieve.retrieve_diff(
        harness_dir,
        repo_root=repo,
        base=base_sha,
        head=head_sha,
        predicted_files=["backend/unrelated.py"],
        title="",
        contracts_touched=[],
    )

    ids = {h.id for h in result.hits}
    assert "EXP-ERRORS-0001" in ids
    assert any("backend/errors.py" in r for h in result.hits for r in h.reasons)


def test_reconcile_reports_unpredicted_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_scripted_repo(repo)

    (repo / "backend").mkdir(parents=True, exist_ok=True)
    (repo / "backend" / "seed.py").write_text("# seed\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "base")
    base_sha = _run_git(repo, "rev-parse", "HEAD")

    (repo / "backend" / "seed.py").write_text("# changed\n", encoding="utf-8")
    (repo / "backend" / "config.py").write_text("# new, unpredicted\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "touch seed and config")
    head_sha = _run_git(repo, "rev-parse", "HEAD")

    harness_dir = tmp_path / ".harness"
    task_path = harness_dir / "tasks" / "TASK-0099.yaml"
    _write_yaml(
        task_path,
        {
            "id": "TASK-0099",
            "predicted_files": ["backend/seed.py"],
            "contracts_touched": [],
        },
    )

    block = retrieve.reconcile(
        harness_dir,
        repo_root=repo,
        task_id="TASK-0099",
        range_spec=f"{base_sha}..{head_sha}",
    )

    assert "backend/config.py" in block["unpredicted"]
    assert "backend/seed.py" not in block["unpredicted"]
    assert set(block["actual_files"]) == {"backend/seed.py", "backend/config.py"}
    assert block["ran_at"]

    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["reconciliation"]["unpredicted"] == block["unpredicted"]
