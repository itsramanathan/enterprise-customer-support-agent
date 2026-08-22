"""verify_experience.py is the anti-slop gate: it must surface overlap with
an existing ACTIVE experience, and it must never recommend promotion to an
invariant unless required_check names a check that could actually run."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import yaml

from tools.harness import verify_experience as ve


def _write_experience(experiences_dir: Path, exp_id: str, *, files: list[str], when: list[str]) -> None:
    data = {
        "id": exp_id,
        "scope": {"repo": "r", "area": "a", "files": files},
        "trigger": {"when": when},
        "state": "ACTIVE",
    }
    (experiences_dir / f"{exp_id}.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _write_candidate(path: Path, **overrides) -> Path:
    data = {
        "id": "EXP-0099",
        "scope": {"repo": "r", "area": "a", "files": ["src/foo.py"]},
        "trigger": {"when": ["about to touch session cookie signing"]},
        "mistake": "concrete mistake text",
        "root_cause": "concrete root cause text",
        "correct_rule": "concrete rule text",
        "required_check": "fixture_check.py must cover X",
    }
    data.update(overrides)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def test_overlap_with_existing_active_experience_is_detected(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    _write_experience(
        experiences_dir,
        "EXP-0001",
        files=["src/foo.py"],
        when=["about to touch session cookie signing"],
    )
    (tmp_path / "fixture_check.py").touch()
    candidate_path = _write_candidate(tmp_path / "candidate.yaml")

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["overlap"], "expected overlap with EXP-0001 to be reported"
    assert result["overlap"][0]["id"] == "EXP-0001"
    assert "src/foo.py" in result["overlap"][0]["matched_files"]
    assert result["recommendation"] == "merge-into-EXP-0001"


def test_no_overlap_when_scope_and_trigger_are_unrelated(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    _write_experience(
        experiences_dir,
        "EXP-0001",
        files=["src/unrelated_module.py"],
        when=["about to configure database connection pooling"],
    )
    candidate_path = _write_candidate(tmp_path / "candidate.yaml")

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["overlap"] == []


def test_refuses_promotion_when_required_check_is_vague_prose(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    candidate_path = _write_candidate(
        tmp_path / "candidate.yaml",
        required_check="add more tests for this someday",
    )

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["recommendation"] != "promote-to-invariant"
    assert result["runnable_check"] is False


def test_refuses_promotion_when_named_check_path_does_not_exist(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    # required_check names a path, but it is never created on disk.
    candidate_path = _write_candidate(tmp_path / "candidate.yaml")

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["recommendation"] != "promote-to-invariant"
    assert result["runnable_check"] is False


def test_promotes_only_when_check_exists_and_trigger_generalizes(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    (tmp_path / "fixture_check.py").touch()
    candidate_path = _write_candidate(tmp_path / "candidate.yaml")

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["runnable_check"] is True
    assert result["generalizable"] is True
    assert result["recommendation"] == "promote-to-invariant"


def test_episodic_trigger_naming_one_commit_is_not_generalizable(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    (tmp_path / "fixture_check.py").touch()
    candidate_path = _write_candidate(
        tmp_path / "candidate.yaml",
        trigger={"when": ["this exact bug happened in commit abc1234"]},
    )

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["generalizable"] is False
    assert result["recommendation"] == "accept-as-episodic"


def test_incomplete_placeholder_fields_are_rejected_outright(tmp_path):
    experiences_dir = tmp_path / "experiences"
    experiences_dir.mkdir()
    candidate_path = _write_candidate(
        tmp_path / "candidate.yaml",
        mistake="PLACEHOLDER — requires human judgment",
    )

    result = ve.verify_candidate(candidate_path, experiences_dir=experiences_dir, repo_root=tmp_path)

    assert result["recommendation"] == "reject-incomplete"
