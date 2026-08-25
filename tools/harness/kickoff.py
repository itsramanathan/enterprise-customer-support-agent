"""Read-only kickoff report: where the build is, and what's next.

    python3 -m tools.harness.kickoff

Prints a human-readable summary sourced from .harness/kickoff.yaml, the
phase narrative in .harness/product_build_memory.md, the task ledger, the
invariant store, and git. Never writes anything.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.harness import check
from tools.harness._store import (
    DEFAULT_HARNESS_DIR,
    load_invariants,
    load_tasks,
    load_yaml,
)

PHASE_HEADING_RE = re.compile(r"^### Phase (\d+) — (.+)$", re.MULTILINE)


def _extract_phase_narrative(product_build_memory: Path, phase_id: int) -> dict[str, str]:
    """Pull a phase's Goal and Definition of done out of product_build_memory.md §6.

    Returns empty strings for fields it can't find rather than raising —
    the narrative is supplementary detail, not a required field.
    """
    text = product_build_memory.read_text(encoding="utf-8")
    headings = list(PHASE_HEADING_RE.finditer(text))
    for i, match in enumerate(headings):
        if int(match.group(1)) != phase_id:
            continue
        start = match.end()
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        section = text[start:end]
        goal = re.search(r"\*\*Goal:\*\*\s*(.+)", section)
        dod = re.search(r"\*\*Definition of done:\*\*\s*(.+)", section)
        return {
            "goal": goal.group(1).strip() if goal else "",
            "definition_of_done": dod.group(1).strip() if dod else "",
        }
    return {"goal": "", "definition_of_done": ""}


def _git_summary() -> str:
    def run(*args: str) -> str | None:
        try:
            result = subprocess.run(
                ["git", *args], capture_output=True, text=True, check=True, timeout=10
            )
            return result.stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError, OSError):
            return None

    branch = run("rev-parse", "--abbrev-ref", "HEAD")
    if branch is None:
        return "git: not a repository"
    dirty = run("status", "--porcelain")
    clean = "clean" if dirty == "" else "dirty" if dirty is not None else "unknown"
    ahead_behind = run("rev-list", "--left-right", "--count", "main...dev")
    ahead_note = ""
    if ahead_behind:
        parts = ahead_behind.split()
        if len(parts) == 2:
            main_only, dev_only = parts
            ahead_note = f", dev is {dev_only} ahead / {main_only} behind main"
    return f"branch={branch}, tree={clean}{ahead_note}"


def _blocking_banner(harness_dir: Path, kickoff: dict[str, Any]) -> list[str]:
    """Derive-and-compare (M1.4/M1.8): kickoff.yaml is hand-written and this
    function never writes it — see the module docstring. It reuses
    check.py's kickoff/ledger contradiction check (the same logic check.py
    itself runs) so a phase kickoff.yaml calls 'next' while the task ledger
    already shows a passing gate for that phase surfaces here as a blocking
    banner instead of silently reading as "not started"."""
    tasks = check._load_task_records(harness_dir)
    contradictions = check.check_kickoff_consistency(kickoff, tasks)
    if not contradictions:
        return []
    lines = ["BLOCKING: kickoff.yaml/task ledger contradiction — run python3 -m tools.harness.check for detail:"]
    lines += [f"  - {f.message}" for f in contradictions]
    lines.append("")
    return lines


def build_report(harness_dir: Path) -> str:
    kickoff_path = harness_dir / "kickoff.yaml"
    kickoff = load_yaml(kickoff_path)  # raises if missing/unparseable

    phases: list[dict[str, Any]] = kickoff.get("phases", [])
    current = next((p for p in phases if p.get("status") == "complete"), None)
    next_phase = next((p for p in phases if p.get("status") == "next"), None)

    lines: list[str] = _blocking_banner(harness_dir, kickoff)
    lines.append(f"project: {kickoff.get('project', '?')}")
    lines.append(f"git: {_git_summary()}")
    lines.append("")

    if current:
        lines.append(f"Current phase: {current['id']} — {current['name']} (complete)")
    else:
        lines.append("Current phase: none marked complete")

    if not next_phase:
        lines.append("Next phase: none marked 'next' in kickoff.yaml")
        return "\n".join(lines)

    lines.append(f"Next phase: {next_phase['id']} — {next_phase['name']}")

    narrative = _extract_phase_narrative(
        harness_dir / "product_build_memory.md", next_phase["id"]
    )
    if narrative["goal"]:
        lines.append(f"  Goal: {narrative['goal']}")
    if narrative["definition_of_done"]:
        lines.append(f"  Definition of done: {narrative['definition_of_done']}")

    open_decisions = [d for d in kickoff.get("open_decisions", []) if d.get("status") == "open"]
    blocking = [d for d in open_decisions if next_phase["id"] in d.get("blocks", [])]
    # An influencing decision shapes a contract in this phase without stopping it.
    # Section 10 of the plan says to choose reversible defaults while one is open,
    # so rendering it as a block would stall work the plan says can proceed.
    influencing = [d for d in open_decisions if next_phase["id"] in d.get("influences", [])]

    lines.append("")
    if blocking:
        lines.append(f"BLOCKED — {len(blocking)} open decision(s) block phase {next_phase['id']}:")
        for d in blocking:
            lines.append(f"  - {d['id']}: {d['question']}")
    else:
        lines.append(f"Not blocked: no open decisions block phase {next_phase['id']}.")

    if influencing:
        lines.append("")
        lines.append(
            f"Proceed, but {len(influencing)} open decision(s) shape phase {next_phase['id']} — "
            "record whatever you choose as a reversible default, not a settled decision:"
        )
        for d in influencing:
            lines.append(f"  - {d['id']}: {d['question']}")

    tasks = load_tasks(harness_dir)
    proposed = [t for t in tasks if t.get("status") == "proposed"]
    lines.append("")
    if proposed:
        lines.append("Proposed next task(s):")
        for t in proposed:
            lines.append(f"  - {t['id']}: {t['title']} (phase {t.get('phase')})")
    else:
        lines.append("Proposed next task(s): none found in .harness/tasks/")

    invariants = load_invariants(harness_dir)
    active = [inv for inv in invariants if inv.get("state") == "ACTIVE"]
    lines.append("")
    lines.append(f"ACTIVE invariants ({len(active)}) — store is not yet phase-tagged, showing all:")
    for inv in active:
        flag = " [UNENFORCED — proof_status: pending]" if inv.get("proof_status") == "pending" else ""
        lines.append(f"  - {inv['id']} ({inv.get('severity')}): {inv['statement'].strip()}{flag}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--harness-dir",
        type=Path,
        default=DEFAULT_HARNESS_DIR,
        help="Path to the .harness directory (default: repo's own).",
    )
    args = parser.parse_args()

    try:
        report = build_report(args.harness_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"kickoff.yaml missing or unparseable: {exc}", file=sys.stderr)
        return 1
    print(report)
    return 1 if report.startswith("BLOCKING:") else 0


if __name__ == "__main__":
    raise SystemExit(main())
