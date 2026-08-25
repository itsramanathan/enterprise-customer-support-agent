"""Run the three required gates for a task and write results into its YAML.

    python3 -m tools.harness.gate TASK-0001 [--dry-run]

Gates, per .harness/tasks/SCHEMA.yaml:
  developer_loop  - runnable here: pytest + mypy at repo root, plus frontend
                     lint/typecheck/test if frontend/package.json exists.
  agentic_loop    - NOT automatable by this script. A human or a reviewing
                    agent has to actually read the diff and judge it; this
                    script cannot fake that judgment. `review.py` is the sole
                    sanctioned writer of this gate — gate.py only READS the
                    existing recorded verdict (if any) to decide fail-closed
                    exit status; it never writes this key.
  browser_qa      - runs the Playwright suite in e2e/ if present. If e2e/
                    does not exist, recorded skipped with the reason, never
                    pass — an untested claim is not a passing gate.

This script never records `pass` for a gate it did not actually run.

Fail-closed: `main()` exits nonzero unless every required gate — including
the agentic_loop verdict already on disk, written by review.py — is `pass`
with fresh provenance (head_sha equal to current HEAD, tree_clean true).
`pending` and `skipped` are failures, not passes: an untested or unreviewed
claim does not satisfy the gate. `--dry-run` still always exits 0 — it never
writes anything for the fail-closed check to evaluate.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.harness._store import load_yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / ".harness" / "tasks"
EVIDENCE_LIMIT = 4000  # chars kept per gate; truncated evidence is still real output

# Gates gate.py itself is allowed to write. agentic_loop is deliberately
# excluded — review.py owns it (see module docstring).
_GATE_PY_OWNED_GATES = ("developer_loop", "browser_qa")


@dataclass
class GateResult:
    status: str  # pass | fail | skipped | pending
    evidence: str
    command: str = ""


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    """Run a command for real and return (returncode, combined output)."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    output = proc.stdout + proc.stderr
    return proc.returncode, output


def _truncate(text: str, limit: int = EVIDENCE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, {len(text) - limit} more chars]"


def run_developer_loop(dry_run: bool) -> GateResult:
    commands: list[list[str]] = [
        ["pytest", "-q"],
        ["mypy", "src"],
    ]
    frontend_dir = REPO_ROOT / "frontend"
    has_frontend = (frontend_dir / "package.json").exists()
    if has_frontend:
        commands += [
            ["npm", "run", "lint"],
            ["npm", "run", "typecheck"],
            ["npm", "run", "test"],
        ]

    command_desc = "; ".join(" ".join(cmd) for cmd in commands)

    if dry_run:
        plan = "\n".join(
            " ".join(cmd) + (f"  (cwd={frontend_dir})" if cmd[0] == "npm" else "")
            for cmd in commands
        )
        return GateResult(status="pending", evidence=f"[dry-run] would run:\n{plan}", command=command_desc)

    evidence_parts: list[str] = []
    all_passed = True
    for cmd in commands:
        cwd = frontend_dir if cmd[0] == "npm" else REPO_ROOT
        returncode, output = _run(cmd, cwd)
        passed = returncode == 0
        all_passed = all_passed and passed
        evidence_parts.append(
            f"$ {' '.join(cmd)} (cwd={cwd.relative_to(REPO_ROOT) or '.'})\n"
            f"exit={returncode}\n{_truncate(output)}"
        )
    status = "pass" if all_passed else "fail"
    return GateResult(
        status=status,
        evidence=_truncate("\n\n".join(evidence_parts), EVIDENCE_LIMIT * len(commands)),
        command=command_desc,
    )


def run_agentic_loop(dry_run: bool) -> GateResult:
    note = (
        "agentic_loop cannot be certified by this script — it requires a "
        "human or reviewing agent to read the actual diff and judge it. "
        "Recorded pending; fill this in by hand after review."
    )
    if dry_run:
        return GateResult(status="pending", evidence=f"[dry-run] would record: {note}")
    return GateResult(status="pending", evidence=note)


# The browser gate always runs headed. Headless can pass on rendering, focus
# and visibility failures that only surface once a compositor is involved, and
# INV-QA-0001 exists because green automated gates are not evidence a
# user-facing outcome works — a browser gate that never shows a browser makes a
# weaker claim than it appears to. `--workers=1` is part of the same decision
# rather than a performance knob: headed workers open real windows that steal
# focus from one another, so parallelism becomes flake the moment the run is
# visible.
#
# On a headless Linux host (CI) this requires a virtual display; the workflow
# wraps the same invocation in `xvfb-run`. See .github/workflows/harness-gate.yml.
HEADED_ARGS = ["--headed", "--workers=1"]


def run_browser_qa(dry_run: bool) -> GateResult:
    e2e_dir = REPO_ROOT / "e2e"
    if not e2e_dir.exists():
        reason = f"e2e/ does not exist at {e2e_dir}; no Playwright suite to run."
        return GateResult(status="skipped", evidence=reason)

    npx = shutil.which("npx")
    base = ["npx", "playwright", "test"] if npx else ["playwright", "test"]
    cmd = base + HEADED_ARGS
    command_desc = " ".join(cmd) + f" (cwd={e2e_dir})"
    if dry_run:
        return GateResult(status="pending", evidence=f"[dry-run] would run: {' '.join(cmd)} (cwd={e2e_dir})", command=command_desc)

    returncode, output = _run(cmd, e2e_dir)
    status = "pass" if returncode == 0 else "fail"
    return GateResult(status=status, evidence=_truncate(output), command=command_desc)


def _current_head_sha(cwd: Path) -> str | None:
    """Return the repo's current HEAD sha, or None if `cwd` isn't a git repo
    (or git isn't available). Callers must treat None as "can't verify" and
    fail closed, not as a green light."""
    returncode, output = _run(["git", "rev-parse", "HEAD"], cwd)
    return output.strip() if returncode == 0 else None


def _tree_is_clean(cwd: Path) -> bool | None:
    """True if `git status --porcelain` is empty, None if it couldn't be
    determined (not a git repo). Never coerce None to True — an
    undeterminable tree state is not a clean one."""
    returncode, output = _run(["git", "status", "--porcelain"], cwd)
    if returncode != 0:
        return None
    return output.strip() == ""


# Paths whose commits don't invalidate a gate's freshness. Deliberately
# narrow: ONLY the task ledger records themselves. Recording a verdict (or
# gate.py rerunning) necessarily creates a commit that touches these paths
# and only these paths, and that commit must not retroactively stale-out the
# very verdict it just committed — see `_recorded_head_is_fresh`. A change
# to gate.py/review.py themselves (tools/harness/**) or to a test
# (tests/**) is NOT exempted: a changed tool or test genuinely invalidates
# evidence produced by the previous version of it.
LEDGER_PATH_PREFIX = ".harness/tasks/"


def _recorded_head_is_fresh(recorded_head: str | None, current_head: str | None, cwd: Path) -> bool:
    """A recorded `head_sha` is fresh if it equals current HEAD, OR if it is
    an ancestor of current HEAD and every commit between them touches only
    ledger paths (LEDGER_PATH_PREFIX). The second case is what makes an
    exit-0 state reachable at all: writing a gate's result, or committing
    that write, is itself a ledger-only commit that must not immediately
    stale out the verdict it just recorded. The moment any intervening
    commit touches anything else — real code, tests, tooling — freshness is
    refused; that is the actual invalidation signal (evidence about code
    state X does not describe code state X+1)."""
    if recorded_head is None or current_head is None:
        return False
    if recorded_head == current_head:
        return True

    is_ancestor_rc, _ = _run(["git", "merge-base", "--is-ancestor", recorded_head, current_head], cwd)
    if is_ancestor_rc != 0:
        return False  # not an ancestor (or an unresolvable/unrelated sha) -> not fresh

    rev_list_rc, rev_list_out = _run(["git", "rev-list", f"{recorded_head}..{current_head}"], cwd)
    if rev_list_rc != 0:
        return False
    intervening_commits = rev_list_out.split()

    for commit in intervening_commits:
        diff_rc, diff_out = _run(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", commit], cwd)
        if diff_rc != 0:
            return False
        changed_files = [line for line in diff_out.splitlines() if line]
        if any(not f.startswith(LEDGER_PATH_PREFIX) for f in changed_files):
            return False  # a non-ledger file changed after the verdict was recorded
    return True


def _dump_yaml(path: Path, data: Any) -> None:
    import yaml

    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True, width=88)


def run_gates_for_task(task_id: str, dry_run: bool = False) -> dict[str, GateResult]:
    results = {
        "developer_loop": run_developer_loop(dry_run),
        "agentic_loop": run_agentic_loop(dry_run),
        "browser_qa": run_browser_qa(dry_run),
    }
    if not dry_run:
        _write_results(task_id, results)
    return results


def _write_results(task_id: str, results: dict[str, GateResult]) -> None:
    """Write gate.py-owned gates (developer_loop, browser_qa) with full
    provenance. agentic_loop is deliberately NEVER written here — review.py
    is its sole sanctioned writer (SCHEMA.yaml, M2). Whatever is already on
    disk for agentic_loop (a real verdict, or still `pending`) is left
    untouched, so gate.py can never clobber a review that already ran, and
    can never manufacture one that didn't."""
    task_path = TASKS_DIR / f"{task_id}.yaml"
    if not task_path.exists():
        raise FileNotFoundError(f"no task file at {task_path}")
    task = load_yaml(task_path)
    now = datetime.now(timezone.utc).isoformat()
    head_sha = _current_head_sha(REPO_ROOT)
    tree_clean = _tree_is_clean(REPO_ROOT)
    implementer = task.get("agent")
    for gate_name in _GATE_PY_OWNED_GATES:
        result = results[gate_name]
        task["gates"][gate_name] = {
            "status": result.status,
            "base_sha": head_sha,
            "head_sha": head_sha,
            "tree_clean": tree_clean,
            "command": result.command,
            "evidence": result.evidence,
            "evidence_digest": hashlib.sha256(result.evidence.encode("utf-8")).hexdigest(),
            "reviewer": None,
            "implementer": implementer,
            "ran_at": now,
        }
    task["updated_at"] = now
    _dump_yaml(task_path, task)


def _required_gates_pass_fresh(task_id: str) -> tuple[bool, str]:
    """Fail-closed evaluation of a task's recorded gates against the ledger
    on disk (post-write). Every one of the three required gates must be
    `pass` with a fresh `head_sha` — see `_recorded_head_is_fresh`: equal to
    current HEAD, or an ancestor of it reached only through commits that
    touched ledger paths. `pending`/`skipped` always fail this check
    regardless of which gate carries them — an untested or unreviewed claim
    is not a passing gate.

    `tree_clean` is recorded on every gate for provenance (see
    `_write_results` / review.py) but is deliberately NOT re-checked here:
    the moment either tool writes a gate it necessarily dirties the ledger
    file it just wrote to, so treating "clean right now" as a pass
    precondition would make an exit-0 state unreachable by construction.
    Full status-gate entailment (verified/complete requiring tree_clean:
    true at write time, among other things) is check.py's job, not gate.py's
    — see SCHEMA.yaml's status-gate entailment rule, checked by M1.1.
    Returns (ok, human-readable reason)."""
    task_path = TASKS_DIR / f"{task_id}.yaml"
    task = load_yaml(task_path)
    current_head = _current_head_sha(REPO_ROOT)
    reasons: list[str] = []
    for gate_name in ("developer_loop", "agentic_loop", "browser_qa"):
        gate = task.get("gates", {}).get(gate_name) or {}
        status = gate.get("status")
        if status != "pass":
            reasons.append(f"{gate_name}: status={status!r} (required: pass)")
            continue
        recorded_head = gate.get("head_sha")
        if not _recorded_head_is_fresh(recorded_head, current_head, REPO_ROOT):
            reasons.append(
                f"{gate_name}: stale — recorded head_sha={recorded_head!r}, "
                f"current HEAD={current_head!r} (not reachable through ledger-only commits)"
            )
    return (not reasons), "; ".join(reasons)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", help="e.g. TASK-0001")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would run without running it or writing the task file",
    )
    args = parser.parse_args(argv)

    results = run_gates_for_task(args.task_id, dry_run=args.dry_run)

    for gate_name, result in results.items():
        print(f"[{gate_name}] {result.status}")
        print(result.evidence)
        print()

    if args.dry_run:
        return 0

    ok, reason = _required_gates_pass_fresh(args.task_id)
    if not ok:
        print(f"GATE FAILED (fail-closed): {reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
