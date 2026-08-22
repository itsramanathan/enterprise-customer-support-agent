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
