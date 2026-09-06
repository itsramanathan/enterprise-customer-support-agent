"""Draft a candidate experience from a task's evidence.

    python3 -m tools.harness.compile_experience TASK-0001

This is the write-back half of the loop: it turns what a task's commits and
gates actually show into a candidate for .harness/learned/experiences/, so a
lesson does not die with the session transcript. It is deliberately NOT the
whole loop — it drafts evidence, it does not invent insight. Judgment fields
(mistake, root_cause, correct_rule, trigger.when) are emitted as placeholders
for a human or reviewing agent to fill in; a script has no way to know what
was actually learned, only what changed — EXCEPT where a `kind: defect`
analysis (`TASK-NNNN.analysis.yaml`, fix 16 §5) has already written the
root cause, class and strategy down: those seed root_cause / trigger.when /
correct_rule / required_check verbatim, and a defect analysis is itself a
lesson signal (see `_seed_from_analysis`).

Output goes to .harness/learned/_candidates/, never into experiences/
directly — promotion is verify_experience.py's job plus a human decision,
never this script's.

If a task shows no failed gate and no correction commit, it taught nothing
mechanically detectable. Writing a placeholder entry anyway is exactly the
learned-slop failure this design exists to prevent, so it writes nothing and
says so.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.harness._placeholder import PLACEHOLDER_MARK
from tools.harness._store import load_yaml, write_yaml_atomic
from tools.harness._yaml import DuplicateKeyError

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / ".harness" / "tasks"
EXPERIENCES_DIR = REPO_ROOT / ".harness" / "learned" / "experiences"
CANDIDATES_DIR = REPO_ROOT / ".harness" / "learned" / "_candidates"

_CORRECTION_RE = re.compile(r"\bfix\b", re.IGNORECASE)


def _next_experience_id() -> str:
    existing_ids: set[int] = set()
    for path in EXPERIENCES_DIR.glob("EXP-*.yaml"):
        match = re.match(r"EXP-(\d+)", path.stem)
        if match:
            existing_ids.add(int(match.group(1)))
    for path in CANDIDATES_DIR.glob("EXP-*.yaml"):
        match = re.match(r"EXP-(\d+)", path.stem)
        if match:
            existing_ids.add(int(match.group(1)))
    next_n = max(existing_ids, default=0) + 1
    return f"EXP-{next_n:04d}"


def _diff_files(commits: list[str]) -> list[str]:
    """Union of files touched across the task's commits, via `git show`."""
    if not commits:
        return []
    files: set[str] = set()
    for sha in commits:
        # commits list entries look like "7f2b49b # comment" in some task
        # files; take only the leading token as the actual sha.
        sha_token = sha.split()[0]
        proc = subprocess.run(
            ["git", "show", "--name-only", "--pretty=format:", sha_token],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            line = line.strip()
            if line:
                files.add(line)
    return sorted(files)


def _commit_subject(sha: str) -> str:
    """Real commit subject line — task YAML only stores bare shas (any trailing
    `# comment` after a sha is a YAML comment, stripped by the parser, not
    part of the value), so the message has to come from git itself."""
    proc = subprocess.run(
        ["git", "log", "-1", "--format=%s", sha],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _has_correction(task: dict[str, Any]) -> bool:
    for commit in task.get("commits") or []:
        sha_token = str(commit).split()[0]
        if _CORRECTION_RE.search(_commit_subject(sha_token)):
            return True
    return False


def _has_failed_gate(task: dict[str, Any]) -> bool:
    gates = task.get("gates") or {}
    return any((gate or {}).get("status") == "fail" for gate in gates.values())


def _load_defect_analysis(tasks_dir: Path, task_id: str) -> dict[str, Any] | None:
    """Fix 16 U7 (§5): the task's `TASK-NNNN.analysis.yaml` when it exists
    AND is `kind: defect`; `None` otherwise (no file, or a feature /
    design_change analysis — those carry a motivation, not a root cause,
    so they seed nothing). Raises DuplicateKeyError like every other read
    here — fix 03 §5, a candidate must never be derived from a record that
    could not be loaded faithfully."""
    path = tasks_dir / f"{task_id}.analysis.yaml"
    if not path.exists():
        return None
    analysis = load_yaml(path)
    return analysis if analysis.get("kind") == "defect" else None


def _seed_from_analysis(candidate: dict[str, Any], analysis: dict[str, Any]) -> None:
    """Replace the judgment placeholders a defect analysis has ALREADY
    answered — mechanically, field for field, never inventing:
      root_cause     <- why.statement   (the analysis's root cause IS this)
      correct_rule   <- strategy        (how the class is closed)
      trigger.when   <- [class]         (the recurring pattern that should
                                         surface this experience)
      required_check <- why.reproduction (a runnable RED nodeid)
    `mistake`, `scope.area`, `confidence` stay placeholders: what went
    wrong in the PROCESS and whether it generalises remain judgment. A
    blank/placeholder analysis field leaves the candidate's placeholder in
    place rather than seeding an empty string — and so does a `why:` that is
    not a mapping at all (a scalar or list cannot be read faithfully, fix 03
    §5): the two `why`-derived fields stay placeholders, the rest still seed."""

    def _text(value: Any) -> str | None:
        if isinstance(value, str) and value.strip() and "PLACEHOLDER" not in value:
            return value.strip()
        return None

    why_raw = analysis.get("why")
    why: dict[str, Any] = why_raw if isinstance(why_raw, dict) else {}
    if (statement := _text(why.get("statement"))) is not None:
        candidate["root_cause"] = statement
    if (strategy := _text(analysis.get("strategy"))) is not None:
        candidate["correct_rule"] = strategy
    if (cls := _text(analysis.get("class"))) is not None:
        candidate["trigger"]["when"] = [cls]
    if (reproduction := _text(why.get("reproduction"))) is not None:
        candidate["required_check"] = reproduction


def compile_experience(task_id: str, *, tasks_dir: Path | None = None) -> Path | None:
    """`tasks_dir` overrides the module-level `TASKS_DIR` (default: this
    repo's `.harness/tasks`) — needed so `main()`'s `--harness-dir` can
    point this at a temp harness for testing, without every OTHER caller
    (or the module-level default) needing to change."""
    tasks_dir = tasks_dir or TASKS_DIR
    task_path = tasks_dir / f"{task_id}.yaml"
    if not task_path.exists():
        raise FileNotFoundError(f"no task file at {task_path}")
    task = load_yaml(task_path)
    # Fix 16 U7: a defect analysis is a third mechanical signal — the task
    # was opened BECAUSE something was wrong, and its root cause is already
    # written down. Without it TASK-0006..0009 (RED/GREEN subjects, every
    # gate passing) drafted nothing at all.
    analysis = _load_defect_analysis(tasks_dir, task_id)

    if not _has_failed_gate(task) and not _has_correction(task) and analysis is None:
        print(
            f"{task_id}: no lesson detected (no failed gate, no correction commit, "
            "no defect analysis) — writing nothing"
        )
        return None

    CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)
    exp_id = _next_experience_id()
    commits = task.get("commits") or []
    files = _diff_files(commits)
    now = datetime.now(timezone.utc).date().isoformat()

    candidate: dict[str, Any] = {
        "id": exp_id,
        "_source_task": task_id,
        "_prepared_by": "compile_experience.py — evidence only, not insight",
        "scope": {
            "repo": REPO_ROOT.name,
            "area": f"{PLACEHOLDER_MARK} — name the subsystem (e.g. frontend-auth)",
            "files": files,
        },
        "trigger": {
            "when": [
                f"{PLACEHOLDER_MARK} — describe the recurring situation that should "
                "surface this experience, not just this one incident",
            ],
        },
        "mistake": f"{PLACEHOLDER_MARK} — requires human/reviewing-agent judgment: what went wrong?",
        "root_cause": f"{PLACEHOLDER_MARK} — requires human/reviewing-agent judgment: why did it go wrong?",
        "correct_rule": f"{PLACEHOLDER_MARK} — requires human/reviewing-agent judgment: what rule prevents recurrence?",
        "required_check": f"{PLACEHOLDER_MARK} — name a check that could actually be run to enforce correct_rule",
        "example_fix": f"task {task_id}, commits: {', '.join(c.split()[0] for c in commits) or 'none'}",
        "confidence": f"{PLACEHOLDER_MARK} — low until a human confirms this generalizes",
        "times_prevented": 0,
        "created_at": now,
        "last_verified": now,
        "superseded_by": None,
        "state": "ACTIVE",
    }
    if analysis is not None:
        _seed_from_analysis(candidate, analysis)

    out_path = CANDIDATES_DIR / f"{exp_id}.yaml"
    write_yaml_atomic(out_path, candidate)
    print(f"{task_id}: wrote candidate {out_path}")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", help="e.g. TASK-0001")
    parser.add_argument(
        "--harness-dir",
        type=Path,
        default=None,
        help="Path to a .harness directory (default: this repo's .harness). "
        "Exists so tests can point this at a fixture tree.",
    )
    args = parser.parse_args(argv)
    tasks_dir = (args.harness_dir / "tasks") if args.harness_dir else None
    try:
        compile_experience(args.task_id, tasks_dir=tasks_dir)
    except DuplicateKeyError as exc:
        # Fix 03 §5: a tool must never write into a record it could not
        # load faithfully — including a new candidate derived FROM one.
        print(f"refuse: {exc.path}:{exc.line}: key {exc.key!r} repeated", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
