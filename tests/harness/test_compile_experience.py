"""compile_experience.py drafts evidence, it never writes a lesson unless
there is a mechanical signal (a failed gate or a correction commit), and it
never writes into experiences/ directly — only into _candidates/."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import yaml

from tools.harness import compile_experience as ce


def _write_task(tasks_dir: Path, task_id: str, *, commits: list[str], gates_fail: bool) -> Path:
    gate_status = "fail" if gates_fail else "pass"
    task = {
        "id": task_id,
        "commits": commits,
        "gates": {
            "developer_loop": {"status": gate_status, "evidence": "e", "ran_at": "t"},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "skipped", "evidence": "no e2e", "ran_at": None},
        },
    }
    path = tasks_dir / f"{task_id}.yaml"
    path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
    return path


def _patch_dirs(monkeypatch, tmp_path):
    tasks_dir = tmp_path / "tasks"
    experiences_dir = tmp_path / "experiences"
    candidates_dir = tmp_path / "_candidates"
    tasks_dir.mkdir()
    experiences_dir.mkdir()
    monkeypatch.setattr(ce, "TASKS_DIR", tasks_dir)
    monkeypatch.setattr(ce, "EXPERIENCES_DIR", experiences_dir)
    monkeypatch.setattr(ce, "CANDIDATES_DIR", candidates_dir)
    return tasks_dir, experiences_dir, candidates_dir


def test_no_lesson_detected_writes_nothing(tmp_path, monkeypatch, capsys):
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(tasks_dir, "TASK-0100", commits=["abc1234 chore: tidy comments"], gates_fail=False)

    result = ce.compile_experience("TASK-0100")

    assert result is None
    assert not candidates_dir.exists() or not list(candidates_dir.iterdir())
    assert "no lesson detected" in capsys.readouterr().out


def test_failed_gate_produces_a_candidate_never_in_experiences_dir(tmp_path, monkeypatch):
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(tasks_dir, "TASK-0101", commits=["abc1234 chore: tidy comments"], gates_fail=True)
    monkeypatch.setattr(ce, "_diff_files", lambda commits: ["src/foo.py"])

    result = ce.compile_experience("TASK-0101")

    assert result is not None
    assert result.parent == candidates_dir
    assert not (experiences_dir / result.name).exists()
    written = yaml.safe_load(result.read_text(encoding="utf-8"))
    assert written["scope"]["files"] == ["src/foo.py"]
    assert "PLACEHOLDER" in written["mistake"]  # judgment field left for a human


def test_correction_commit_without_gate_failure_still_produces_a_candidate(tmp_path, monkeypatch):
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(
        tasks_dir,
        "TASK-0102",
        commits=["abc1234"],
        gates_fail=False,
    )
    # _has_correction reads the real commit subject via git, since the task
    # YAML only stores bare shas (any "# comment" after one is stripped by
    # the YAML parser, not part of the value) — stub that lookup here.
    monkeypatch.setattr(ce, "_commit_subject", lambda sha: "fix(auth): sign session cookies")
    monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

    result = ce.compile_experience("TASK-0102")

    assert result is not None
    assert result.parent == candidates_dir


def test_proposed_id_does_not_collide_with_existing_experiences(tmp_path, monkeypatch):
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    (experiences_dir / "EXP-0003.yaml").write_text(yaml.safe_dump({"id": "EXP-0003"}), encoding="utf-8")
    _write_task(tasks_dir, "TASK-0103", commits=["abc1234"], gates_fail=False)
    monkeypatch.setattr(ce, "_commit_subject", lambda sha: "fix: something")
    monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

    result = ce.compile_experience("TASK-0103")

    assert result is not None
    assert result.name == "EXP-0004.yaml"


# --- fix 16 U7: seed judgment fields from a defect analysis ------------------


def _write_analysis(tasks_dir: Path, task_id: str, *, kind: str = "defect") -> Path:
    doc = {
        "id": task_id,
        "tier": "full",
        "kind": kind,
        "why": {
            "statement": "the retry loop never backs off",
            "evidence": ["docs/x.md"],
            "reproduction": "tests/test_retry.py::test_backoff_grows" if kind == "defect" else None,
        },
        "class": "every retry loop that talks to a downed dependency",
        "impact": {"sites": [], "contracts": [], "invariants_affected": [], "adrs": ["ADR-0001"],
                   "sole_instance": True, "sole_instance_reason": "one loop"},
        "strategy": "route every retry through one backoff policy",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }
    path = tasks_dir / f"{task_id}.analysis.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def test_defect_analysis_is_a_lesson_signal_and_seeds_root_cause_rule_trigger_and_check(
    tmp_path, monkeypatch
):
    """fix16 §5: a completed defect task with an analysis auto-drafts the
    EXP from why/class/strategy — no failed gate or `fix` subject needed
    (TASK-0006..0009's real shape: RED/GREEN subjects, gates all pass, so
    the pre-U7 trigger wrote NOTHING for any of the four defects)."""
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(tasks_dir, "TASK-0104", commits=["abc1234"], gates_fail=False)
    _write_analysis(tasks_dir, "TASK-0104")
    monkeypatch.setattr(ce, "_commit_subject", lambda sha: "harness(TASK-0104): GREEN — closed")
    monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

    result = ce.compile_experience("TASK-0104")

    assert result is not None
    written = yaml.safe_load(result.read_text(encoding="utf-8"))
    assert written["root_cause"] == "the retry loop never backs off"
    assert written["correct_rule"] == "route every retry through one backoff policy"
    assert written["trigger"]["when"] == ["every retry loop that talks to a downed dependency"]
    assert written["required_check"] == "tests/test_retry.py::test_backoff_grows"
    assert "PLACEHOLDER" in written["mistake"]  # still judgment


def test_feature_analysis_is_not_a_signal_and_does_not_seed(tmp_path, monkeypatch, capsys):
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(tasks_dir, "TASK-0105", commits=["abc1234"], gates_fail=False)
    _write_analysis(tasks_dir, "TASK-0105", kind="feature")
    monkeypatch.setattr(ce, "_commit_subject", lambda sha: "feat: something")
    monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

    assert ce.compile_experience("TASK-0105") is None
    assert "no lesson detected" in capsys.readouterr().out


def test_defect_analysis_seeds_even_when_a_failed_gate_already_triggered(tmp_path, monkeypatch):
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(tasks_dir, "TASK-0106", commits=["abc1234"], gates_fail=True)
    _write_analysis(tasks_dir, "TASK-0106")
    monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

    result = ce.compile_experience("TASK-0106")

    assert result is not None
    written = yaml.safe_load(result.read_text(encoding="utf-8"))
    assert written["root_cause"] == "the retry loop never backs off"
    assert "PLACEHOLDER" not in written["required_check"]


def test_without_an_analysis_the_root_cause_stays_a_placeholder(tmp_path, monkeypatch):
    """Existing behaviour is untouched when no analysis file exists."""
    tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, tmp_path)
    _write_task(tasks_dir, "TASK-0107", commits=["abc1234"], gates_fail=True)
    monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

    result = ce.compile_experience("TASK-0107")

    assert result is not None
    written = yaml.safe_load(result.read_text(encoding="utf-8"))
    assert "PLACEHOLDER" in written["root_cause"]
    assert "PLACEHOLDER" in written["correct_rule"]
    assert "PLACEHOLDER" in written["required_check"]


def _write_analysis_text(tasks_dir: Path, task_id: str, text: str) -> None:
    (tasks_dir / f"{task_id}.analysis.yaml").write_text(text, encoding="utf-8")


def test_non_mapping_why_leaves_the_why_placeholders_and_still_seeds_the_rest(tmp_path, monkeypatch):
    """A `kind: defect` analysis whose `why:` is a string or a list cannot be
    read faithfully for root_cause / required_check — those stay
    PLACEHOLDER (the documented blank-field rule), while class / strategy
    still seed. Never a traceback."""
    for task_id, why_text in (("TASK-0108", "why: just a string"), ("TASK-0109", "why: [a]")):
        base = tmp_path / task_id
        base.mkdir()
        tasks_dir, experiences_dir, candidates_dir = _patch_dirs(monkeypatch, base)
        _write_task(tasks_dir, task_id, commits=[], gates_fail=False)
        _write_analysis_text(tasks_dir, task_id, f"kind: defect\n{why_text}\nclass: c\nstrategy: s\n")
        monkeypatch.setattr(ce, "_diff_files", lambda commits: [])

        result = ce.compile_experience(task_id, tasks_dir=tasks_dir)

        assert result is not None
        written = yaml.safe_load(result.read_text(encoding="utf-8"))
        assert "PLACEHOLDER" in written["root_cause"]
        assert "PLACEHOLDER" in written["required_check"]
        assert written["correct_rule"] == "s"
        assert written["trigger"]["when"] == ["c"]
