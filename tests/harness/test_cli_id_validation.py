"""Fix 14 (review found during the fix13 re-gate): argparse's own
`required=True` only checks that a flag was PRESENT — `--reviewer ""` and
`--reviewer "   "` satisfy it exactly like a real id, so an empty or
whitespace-only identity/id argument sails through argparse unchanged.

The concrete bug: `python3 -m tools.harness.review TASK-0005 --verdict
pass --range A..B --reviewer ""` RECORDED `agentic_loop=pass` with
`reviewer: ''` — `check.py`'s `gate_is_valid_pass` would eventually catch
this (`if not reviewer`), but only after the bad record was already
written. The writer must refuse before writing, not rely on a later
reader to notice.

Audited every other identity/id-shaped CLI argument in gate.py, risk.py,
and retrieve.py for the same class (an argument that reaches the tool's
own logic — and, in review.py's case, a ledger write — unvalidated):

  - review.py --reviewer: THE bug. Writes `reviewer: ''` verbatim into
    gates.agentic_loop. Silent ledger corruption, not merely a crash.
  - gate.py task_id: an empty/whitespace task_id resolves to
    `tasks_dir / '.yaml'`. --dry-run doesn't check the task exists at
    all (by design — dry-run prints what WOULD run without reading any
    task file), so `gate.py "" --dry-run` produces plausible-looking
    dry-run output for a task that was never named. Without --dry-run,
    `_write_results` raises an uncaught `FileNotFoundError` — a raw
    traceback, not a clean `refuse:`, though the ledger is never
    corrupted (the existence check runs before any write).
  - risk.py target: `_resolve_risk_path("")` falls through to
    `Path("")`, which Python resolves to `Path(".")` — an
    `IsADirectoryError` crash from `load_roundtrip`, verified
    empirically. Uncaught traceback, no ledger corruption (nothing is
    ever loaded to write from).
  - retrieve.py reconcile --range: an empty range partitions to
    `base=""`, `head=""`, and `_changed_files` runs `git diff
    --name-only ..` — verified empirically to raise an uncaught
    `subprocess.CalledProcessError` (git: "'..' is outside repository").
    Uncaught traceback; `reconcile()`'s own write-at-the-end ordering
    means the task file is never touched.
  - retrieve.py's bare `--files`/`--diff` positional `task_id` (`nargs="?"`)
    is allowed to be ABSENT (that's the `--files`-only form) but must
    still be rejected if explicitly passed as `""`/whitespace.

Only review.py's bug is silent ledger corruption; the other three are
"uncaught traceback instead of a clean refuse" — a real defect (the
CLI's failure mode should be consistent everywhere: `refuse: ...` on
stderr, non-zero exit, nothing written), just a less severe one. All four
get the same treatment: `tools.harness._cli_ids.non_blank_id` /
`non_blank_range` as an argparse `type=`, refusing at the parsing
boundary before any git/filesystem work runs.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import gate, retrieve, review, risk


# --------------------------------------------------------------------------
# review.py --reviewer
# --------------------------------------------------------------------------


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head_sha(cwd: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _setup_review_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str = "implementer-agent"):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "base"], repo)
    base_sha = _head_sha(repo)

    (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "implement feature"], repo)

    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9999"
    task_path = tasks_dir / f"{task_id}.yaml"
    task = {
        "id": task_id,
        "agent": agent,
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "updated_at": "1970-01-01T00:00:00Z",
    }
    task_path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "add task file"], repo)

    monkeypatch.setattr(review, "REPO_ROOT", repo)
    monkeypatch.setattr(review, "TASKS_DIR", tasks_dir)
    return repo, task_path, task_id, base_sha


@pytest.mark.parametrize("reviewer_value", ["", "   ", "\t\n"])
def test_review_cli_refuses_empty_or_whitespace_reviewer(
    reviewer_value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, task_path, task_id, base_sha = _setup_review_fixture(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)
    before = task_path.read_text(encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        review.main(
            [task_id, "--verdict", "pass", "--range", f"{base_sha}..{head_sha}", "--reviewer", reviewer_value]
        )

    assert exc_info.value.code != 0
    captured = capsys.readouterr()
    assert "non-empty" in captured.err or "non-empty" in captured.out
    assert task_path.read_text(encoding="utf-8") == before, "an empty/whitespace --reviewer must write nothing"


def test_review_write_verdict_refuses_empty_reviewer_directly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defense in depth: write_verdict() itself validates, independent of
    argparse — it is called in-process by other tests and callers that
    never go through main()'s argument parser at all."""
    repo, task_path, task_id, base_sha = _setup_review_fixture(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)
    before = task_path.read_text(encoding="utf-8")

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="   ",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "refuse" in result.message
    assert "non-empty" in result.message
    assert task_path.read_text(encoding="utf-8") == before


def test_review_self_review_check_still_fires_after_stripping_reviewer_whitespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The existing self-review rule must survive normalisation: a
    --reviewer padded with whitespace around the SAME id as the task's
    `agent` is still self-review, not a technically-different string that
    slips past the comparison."""
    repo, task_path, task_id, base_sha = _setup_review_fixture(tmp_path, monkeypatch, agent="same-agent")
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="  same-agent  ",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "self-review" in result.message


# --------------------------------------------------------------------------
# gate.py task_id
# --------------------------------------------------------------------------


@pytest.mark.parametrize("task_id_value", ["", "   "])
def test_gate_cli_refuses_empty_or_whitespace_task_id(
    task_id_value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "tasks").mkdir(parents=True)

    with pytest.raises(SystemExit) as exc_info:
        gate.main([task_id_value, "--dry-run", "--harness-dir", str(harness_dir)])

    assert exc_info.value.code != 0
    captured = capsys.readouterr()
    assert "non-empty" in captured.err or "non-empty" in captured.out
    # Nothing under tasks/ was ever created or touched.
    assert list((harness_dir / "tasks").iterdir()) == []


# --------------------------------------------------------------------------
# risk.py target
# --------------------------------------------------------------------------


@pytest.mark.parametrize("target_value", ["", "   "])
def test_risk_verify_cli_refuses_empty_or_whitespace_target(target_value: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        risk.main(["verify", target_value])

    assert exc_info.value.code != 0
    captured = capsys.readouterr()
    assert "non-empty" in captured.err or "non-empty" in captured.out


@pytest.mark.parametrize("target_value", ["", "   "])
def test_risk_lint_cli_refuses_empty_or_whitespace_target(target_value: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        risk.main(["lint", target_value])

    assert exc_info.value.code != 0


# --------------------------------------------------------------------------
# retrieve.py reconcile --range
# --------------------------------------------------------------------------


def _init_scripted_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)


def _build_retrieve_fixture(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    _init_scripted_repo(repo)
    (repo / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "base"], repo)

    harness_dir = tmp_path / ".harness"
    task_path = harness_dir / "tasks" / "TASK-0002.yaml"
    task_path.parent.mkdir(parents=True, exist_ok=True)
    task_path.write_text(
        yaml.safe_dump(
            {"id": "TASK-0002", "title": "fixture task", "predicted_files": [], "contracts_touched": []},
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return repo, harness_dir


@pytest.mark.parametrize("range_value", ["", "   ", "nodots", "A..", "..B"])
def test_retrieve_reconcile_cli_refuses_malformed_range_cleanly_not_a_traceback(
    range_value: str, tmp_path: Path
) -> None:
    repo, harness_dir = _build_retrieve_fixture(tmp_path)
    task_path = harness_dir / "tasks" / "TASK-0002.yaml"
    before = task_path.read_text(encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable, "-m", "tools.harness.retrieve", "reconcile", "TASK-0002",
            "--range", range_value, "--repo", str(repo), "--harness-dir", str(harness_dir),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "Traceback" not in result.stderr, (
        f"a malformed --range crashed with a raw traceback instead of a clean refusal:\n{result.stderr}"
    )
    assert task_path.read_text(encoding="utf-8") == before
