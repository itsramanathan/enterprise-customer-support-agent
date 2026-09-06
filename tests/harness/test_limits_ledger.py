"""Fix 09 — known limitations have a recorded disposition and never go quiet.

Closes review point #15. `.harness/sanctioned-exceptions.yaml` becomes a
version-2 disposition ledger: `exceptions` (bound to a currently-raised
finding, unchanged semantics, now also requiring `disposition`) and
`limitations` (known limits NOT bound to any finding — the interrupted-run
leak, the provider-adapter stubs, TASK-0005's `proof: null` claims — which
used to live only in `docs/harness-defects-2026-08-26.md`, invisible to any
tool). Every limitation prints every run (`[WARN] limitation.open`); a
disposition whose bound has passed additionally raises a blocking finding,
so a known limit cannot silently outlive its own deadline.

Uses the same throwaway-git-repo fixture style as
test_attestation_freshness.py, with committer-date control (`GIT_AUTHOR_
DATE`/`GIT_COMMITTER_DATE`) so `deferred_until`/`accepted.review_by`
bounds compare against a deterministic `git log -1 --format=%cs HEAD`,
never wall-clock "today".
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tools.harness import check as check_module


def _git(args: list[str], cwd: Path, *, env: dict[str, str] | None = None) -> None:
    full_env = {**os.environ, **(env or {})}
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=full_env)


def _init_repo(path: Path) -> None:
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str, *, commit_date: str = "2026-06-15T00:00:00") -> None:
    date_env = {"GIT_AUTHOR_DATE": commit_date, "GIT_COMMITTER_DATE": commit_date}
    _git(["add", "-A"], path)
    _git(["commit", "-q", "-m", message], path, env=date_env)


def _kickoff_yaml(current_phase: int) -> str:
    """A phases: list whose highest non-'not-started' id is `current_phase`
    — one further phase is included, explicitly not-started, to prove
    _current_phase does not just take len(phases) - 1."""
    lines = ["phases:"]
    for i in range(current_phase + 2):
        status = "in-progress" if i <= current_phase else "not-started"
        lines.append(f"- id: {i}")
        lines.append(f'  name: "phase {i}"')
        lines.append(f"  status: {status}")
    return "\n".join(lines) + "\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_repo(tmp_path: Path, *, sanctioned_yaml: str, current_phase: int = 0, commit_date: str = "2026-06-15T00:00:00") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / ".harness" / "sanctioned-exceptions.yaml", sanctioned_yaml)
    _write(repo / ".harness" / "kickoff.yaml", _kickoff_yaml(current_phase))
    _write(
        repo / "tests" / "fixture_proof.py",
        "def test_fix09_fixture_proof_passes() -> None:\n    assert True\n",
    )
    _commit_all(repo, "base", commit_date=commit_date)
    return repo


def _kickoff_dict(current_phase: int) -> dict:
    return {
        "phases": [
            {"id": i, "status": "in-progress" if i <= current_phase else "not-started"}
            for i in range(current_phase + 2)
        ]
    }


def _findings_by_check_id(findings: list, check_id: str) -> list:
    return [f for f in findings if f.check_id == check_id]


# --- version -----------------------------------------------------------------


def test_version_1_is_refused(tmp_path: Path) -> None:
    findings = check_module.check_limitations(
        {}, repo_root=_v1_repo_dir(tmp_path)
    )
    assert any(f.check_id == "sanctioned.version" and f.blocking for f in findings), findings


def _v1_repo_dir(tmp_path: Path) -> Path:
    # Under pytest's tmp_path, never a bare mkdtemp(): TMPDIR can be the
    # checkout itself (batch integration R-K; tests/harness/test_temp_dir_hygiene.py).
    tmp = tmp_path / "v1-repo"
    tmp.mkdir()
    _init_repo(tmp)
    _write(tmp / ".harness" / "sanctioned-exceptions.yaml", "exceptions: []\n")
    _commit_all(tmp, "base")
    return tmp


def test_version_1_limitations_are_not_evaluated(tmp_path) -> None:
    """A wrong-version file must not have its limitations honored even if
    it happens to carry a well-formed blocking_now entry — the version
    check must gate everything downstream, fail-closed."""
    sanctioned = """\
version: 1
exceptions: []
limitations:
  - id: LIM-0001
    title: "should not be evaluated"
    owner: repo-owner
    disposition:
      kind: blocking_now
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)
    assert not _findings_by_check_id(findings, "limitation.open")
    assert not _findings_by_check_id(findings, "limitation.blocking")
    assert _findings_by_check_id(findings, "sanctioned.version")


# --- blocking_now --------------------------------------------------------


def test_blocking_now_is_always_blocking(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-always
    title: "a limit that blocks unconditionally"
    owner: repo-owner
    disposition:
      kind: blocking_now
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.open" and f.record == "LIM-always" for f in findings)
    assert any(f.check_id == "limitation.blocking" and f.blocking and f.record == "LIM-always" for f in findings)


# --- before_phase ----------------------------------------------------------


def test_before_phase_warns_while_phase_not_reached(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-phase
    title: "waits for phase 3"
    owner: repo-owner
    disposition:
      kind: before_phase
      phase: 3
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned, current_phase=2)
    findings = check_module.check_limitations(_kickoff_dict(2), repo_root=repo)

    assert any(f.check_id == "limitation.open" and f.record == "LIM-phase" for f in findings)
    assert not any(f.blocking and f.record == "LIM-phase" for f in findings)


def test_before_phase_blocks_once_phase_reached(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-phase
    title: "waits for phase 3"
    owner: repo-owner
    disposition:
      kind: before_phase
      phase: 3
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned, current_phase=3)
    findings = check_module.check_limitations(_kickoff_dict(3), repo_root=repo)

    assert any(f.check_id == "limitation.overdue" and f.blocking and f.record == "LIM-phase" for f in findings)


# --- deferred_until ----------------------------------------------------------


def test_deferred_until_warns_before_the_date(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-date
    title: "deferred a while"
    owner: repo-owner
    disposition:
      kind: deferred_until
      date: "2026-12-01"
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned, commit_date="2026-06-15T00:00:00")
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.open" and f.record == "LIM-date" for f in findings)
    assert not any(f.blocking and f.record == "LIM-date" for f in findings)


def test_deferred_until_blocks_once_the_date_has_passed(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-date
    title: "deferred a while"
    owner: repo-owner
    disposition:
      kind: deferred_until
      date: "2026-01-01"
    recorded_at: "2025-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned, commit_date="2026-06-15T00:00:00")
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.overdue" and f.blocking and f.record == "LIM-date" for f in findings)


# --- accepted ----------------------------------------------------------------


def test_accepted_warns_before_review_by(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-accept
    title: "accepted for now"
    owner: repo-owner
    disposition:
      kind: accepted
      reason: "structural constraint, not fixable"
      review_by: "2026-12-01"
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned, commit_date="2026-06-15T00:00:00")
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.open" and f.record == "LIM-accept" for f in findings)
    assert not any(f.blocking and f.record == "LIM-accept" for f in findings)


def test_accepted_blocks_once_review_by_has_passed(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-accept
    title: "accepted for now"
    owner: repo-owner
    disposition:
      kind: accepted
      reason: "structural constraint, not fixable"
      review_by: "2026-01-01"
    recorded_at: "2025-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned, commit_date="2026-06-15T00:00:00")
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.overdue" and f.blocking and f.record == "LIM-accept" for f in findings)


# --- fixed_by ------------------------------------------------------------------


def test_fixed_by_without_regression_check_only_warns(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-fixing
    title: "being fixed"
    owner: repo-owner
    disposition:
      kind: fixed_by
      fix: "docs/harness-fixes/99-example.md"
    regression_check: null
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.open" and f.record == "LIM-fixing" for f in findings)
    assert not any(f.blocking and f.record == "LIM-fixing" for f in findings)


def test_fixed_by_with_a_regression_check_that_does_not_yet_pass_only_warns(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-fixing
    title: "being fixed"
    owner: repo-owner
    disposition:
      kind: fixed_by
      fix: "docs/harness-fixes/99-example.md"
    regression_check: "tests/fixture_proof.py::test_does_not_exist"
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(f.check_id == "limitation.open" and f.record == "LIM-fixing" for f in findings)
    assert not any(f.blocking and f.record == "LIM-fixing" for f in findings)


def test_fixed_by_with_a_passing_regression_check_is_stale(tmp_path) -> None:
    """The forcing function: once the named regression_check actually
    passes, the fix has landed, and leaving the entry in place is itself
    now the problem — it must be removed, not renewed."""
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-fixing
    title: "being fixed"
    owner: repo-owner
    disposition:
      kind: fixed_by
      fix: "docs/harness-fixes/99-example.md"
    regression_check: "tests/fixture_proof.py::test_fix09_fixture_proof_passes"
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert any(
        f.check_id == "limitation.stale_fixed" and f.blocking and f.record == "LIM-fixing" for f in findings
    ), findings


# --- malformed -----------------------------------------------------------------


def test_malformed_entry_is_a_blocking_finding_naming_the_id(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-broken
    title: "missing a disposition kind"
    owner: repo-owner
    disposition:
      kind: not-a-real-kind
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    malformed = _findings_by_check_id(findings, "limitation.malformed")
    assert malformed, findings
    assert malformed[0].blocking
    assert malformed[0].record == "LIM-broken"


def test_malformed_exceptions_entry_is_blocking_and_not_sanctioned(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions:
  - check_id: some.check
    record: SOME-RECORD
    owner: repo-owner
limitations: []
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    shape_findings = check_module.check_sanctioned_exceptions_shape(repo_root=repo)
    assert any(f.check_id == "sanctioned.malformed" and f.blocking for f in shape_findings), shape_findings

    sanctioned_dict = check_module.load_sanctioned_exceptions(repo)
    assert ("some.check", "SOME-RECORD") not in sanctioned_dict, (
        "an exceptions entry with no disposition must not be honored — fail closed"
    )


def test_wellformed_exceptions_entry_is_honored(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions:
  - check_id: some.check
    record: SOME-RECORD
    owner: repo-owner
    disposition:
      kind: accepted
      reason: "temporarily acceptable"
      review_by: "2099-01-01"
limitations: []
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    shape_findings = check_module.check_sanctioned_exceptions_shape(repo_root=repo)
    assert not any(f.check_id == "sanctioned.malformed" for f in shape_findings), shape_findings

    sanctioned_dict = check_module.load_sanctioned_exceptions(repo)
    assert sanctioned_dict.get(("some.check", "SOME-RECORD")) == "repo-owner"


# --- visibility ----------------------------------------------------------------


def test_every_limitation_appears_even_with_nothing_else_wrong(tmp_path) -> None:
    sanctioned = """\
version: 2
exceptions: []
limitations:
  - id: LIM-quiet
    title: "nothing else is wrong, this must still show up"
    owner: repo-owner
    disposition:
      kind: accepted
      reason: "structural"
      review_by: "2099-01-01"
    recorded_at: "2026-06-01"
"""
    repo = _build_repo(tmp_path, sanctioned_yaml=sanctioned)
    findings = check_module.check_limitations(_kickoff_dict(0), repo_root=repo)

    assert len(findings) == 1
    assert findings[0].check_id == "limitation.open"
    assert findings[0].record == "LIM-quiet"
    assert not findings[0].blocking


# --- real ledger -----------------------------------------------------------------


def test_run_all_does_not_double_report_sanctioned_version(tmp_path) -> None:
    """check_sanctioned_exceptions_shape and check_limitations both call
    _load_disposition_ledger and both return its sanctioned.version
    finding when the file's version is wrong (deliberately, so each is
    standalone-complete for its own unit tests above) — run_all, which
    calls both in the same pass, must dedupe rather than printing the
    identical FAIL line twice."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / ".harness" / "sanctioned-exceptions.yaml", "version: 1\nexceptions: []\n")
    _write(repo / "README.md", "x\n")
    _commit_all(repo, "base")

    findings = check_module.run_all(repo / ".harness", repo_root=repo)

    version_findings = _findings_by_check_id(findings, "sanctioned.version")
    assert len(version_findings) == 1, version_findings


def test_real_ledger_sanctioned_exceptions_loads_and_every_entry_is_valid() -> None:
    """The actual .harness/sanctioned-exceptions.yaml in THIS repo: must be
    version 2, every exceptions/limitations entry must have a valid
    disposition, and any blocking_now entry (or an overdue bound) must be
    named explicitly rather than silently causing this test to fail."""
    from tools.harness._store import REPO_ROOT as REAL_REPO_ROOT

    shape_findings = check_module.check_sanctioned_exceptions_shape(repo_root=REAL_REPO_ROOT)
    malformed = _findings_by_check_id(shape_findings, "sanctioned.malformed")
    assert not malformed, f"malformed exceptions entries: {malformed}"
    assert not _findings_by_check_id(shape_findings, "sanctioned.version"), shape_findings

    import yaml as _yaml  # only for reading kickoff.yaml's phases in this one real-ledger test

    kickoff_path = REAL_REPO_ROOT / ".harness" / "kickoff.yaml"
    kickoff = _yaml.safe_load(kickoff_path.read_text(encoding="utf-8")) or {}

    findings = check_module.check_limitations(kickoff, repo_root=REAL_REPO_ROOT)
    malformed = _findings_by_check_id(findings, "limitation.malformed")
    assert not malformed, f"malformed limitation entries: {malformed}"

    blocking_now = [
        f for f in findings if f.check_id == "limitation.blocking" or f.check_id == "limitation.overdue"
    ]
    # Reported, not hidden: a real blocking_now/overdue entry is not a test
    # failure by itself — but it must be named here rather than discovered
    # only by someone reading check.py's stdout.
    if blocking_now:
        print("REAL LEDGER HAS OVERDUE/BLOCKING LIMITATIONS:", blocking_now)
