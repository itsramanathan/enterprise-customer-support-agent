"""Run the three required gates for a task and write results into its YAML.

    python3 -m tools.harness.gate TASK-0001 [--dry-run]

Gates, per .harness/tasks/SCHEMA.yaml:
  developer_loop  - runnable here: pytest + mypy at repo root, plus frontend
                     lint/typecheck/test if frontend/package.json exists.
  agentic_loop    - NOT automatable by this script. A human or a reviewing
                    agent has to actually read the diff and judge it; this
                    script cannot fake that judgment. Always recorded pending
                    with a note, never pass.
  browser_qa      - runs the Playwright suite in e2e/ if present. If e2e/
                    does not exist, recorded skipped with the reason, never
                    pass — an untested claim is not a passing gate.

This script never records `pass` for a gate it did not actually run.
"""
from __future__ import annotations

import argparse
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


@dataclass
class GateResult:
    status: str  # pass | fail | skipped | pending
    evidence: str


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

    if dry_run:
        plan = "\n".join(
            " ".join(cmd) + (f"  (cwd={frontend_dir})" if cmd[0] == "npm" else "")
            for cmd in commands
        )
        return GateResult(status="pending", evidence=f"[dry-run] would run:\n{plan}")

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
    return GateResult(status=status, evidence=_truncate("\n\n".join(evidence_parts), EVIDENCE_LIMIT * len(commands)))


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
    if dry_run:
        return GateResult(status="pending", evidence=f"[dry-run] would run: {' '.join(cmd)} (cwd={e2e_dir})")

    returncode, output = _run(cmd, e2e_dir)
    status = "pass" if returncode == 0 else "fail"
    return GateResult(status=status, evidence=_truncate(output))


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
    task_path = TASKS_DIR / f"{task_id}.yaml"
    if not task_path.exists():
        raise FileNotFoundError(f"no task file at {task_path}")
    task = load_yaml(task_path)
    now = datetime.now(timezone.utc).isoformat()
    for gate_name, result in results.items():
        task["gates"][gate_name] = {
            "status": result.status,
            "evidence": result.evidence,
            "ran_at": now,
        }
    task["updated_at"] = now
    _dump_yaml(task_path, task)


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

    any_failed = False
    for gate_name, result in results.items():
        print(f"[{gate_name}] {result.status}")
        print(result.evidence)
        print()
        if result.status == "fail":
            any_failed = True

    if args.dry_run:
        return 0
    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
