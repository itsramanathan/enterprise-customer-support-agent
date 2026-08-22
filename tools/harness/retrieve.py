"""Retrieval: given a task (or explicit files), print the memories worth
pasting into the agent's prompt before it starts work.

    python3 -m tools.harness.retrieve TASK-0002
    python3 -m tools.harness.retrieve --files docker-compose.yml

Deliberately simple matching — no embeddings, no vector store, the corpus is
a handful of YAML files:

  * path overlap between predicted_files and each experience's scope.files,
    including directory-prefix matches;
  * keyword overlap between the task's title/contracts_touched and each
    experience's trigger.when;
  * every ACTIVE invariant derived from a matched experience comes along.

Only ACTIVE records are ever returned. Output is ranked, capped at 15, and
each hit says why it surfaced.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.harness._store import DEFAULT_HARNESS_DIR, load_experiences, load_invariants, load_tasks

MAX_HITS = 15
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "and", "the", "to", "of", "is", "in", "on", "or", "be", "at",
    "for", "with", "as", "it", "its", "not", "this", "that", "must", "than",
}


def _tokenize(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOPWORDS and len(w) > 2}


def _path_parts_match(a: str, b: str) -> bool:
    """True if one path is a prefix of the other's directory segments."""
    a_parts = Path(a).parts
    b_parts = Path(b).parts
    shorter, longer = (a_parts, b_parts) if len(a_parts) <= len(b_parts) else (b_parts, a_parts)
    return len(shorter) > 0 and longer[: len(shorter)] == shorter


@dataclass
class Hit:
    kind: str  # "experience" | "invariant"
    id: str
    score: int
    reasons: list[str] = field(default_factory=list)
    record: dict[str, Any] = field(default_factory=dict)


def _match_experiences(
    experiences: list[dict[str, Any]], predicted_files: list[str], keywords: set[str]
) -> list[Hit]:
    hits: list[Hit] = []
    for exp in experiences:
        if exp.get("state") != "ACTIVE":
            continue
        reasons: list[str] = []
        score = 0

        scope_files = exp.get("scope", {}).get("files", [])
        for pf in predicted_files:
            for sf in scope_files:
                if _path_parts_match(pf, sf):
                    reasons.append(f"path overlap: predicted_files '{pf}' ~ scope.files '{sf}'")
                    score += 10

        trigger_text = " ".join(exp.get("trigger", {}).get("when", []))
        trigger_tokens = _tokenize(trigger_text)
        shared = keywords & trigger_tokens
        for tok in sorted(shared):
            reasons.append(f"keyword overlap: '{tok}' in trigger.when and task title/contracts_touched")
            score += 1

        if reasons:
            hits.append(Hit(kind="experience", id=exp["id"], score=score, reasons=reasons, record=exp))
    return hits


def _match_invariants(invariants: list[dict[str, Any]], matched_experience_ids: dict[str, int]) -> list[Hit]:
    hits: list[Hit] = []
    for inv in invariants:
        if inv.get("state") != "ACTIVE":
            continue
        derived_from = inv.get("derived_from", [])
        matched = [exp_id for exp_id in derived_from if exp_id in matched_experience_ids]
        if not matched:
            continue
        score = max(matched_experience_ids[exp_id] for exp_id in matched)
        reasons = [f"derived_from matched experience {exp_id}" for exp_id in matched]
        hits.append(Hit(kind="invariant", id=inv["id"], score=score, reasons=reasons, record=inv))
    return hits


def retrieve(
    harness_dir: Path, predicted_files: list[str], title: str, contracts_touched: list[str]
) -> list[Hit]:
    experiences = load_experiences(harness_dir)
    invariants = load_invariants(harness_dir)

    keywords = _tokenize(title) | _tokenize(" ".join(contracts_touched))

    exp_hits = _match_experiences(experiences, predicted_files, keywords)
    exp_scores = {h.id: h.score for h in exp_hits}
    inv_hits = _match_invariants(invariants, exp_scores)

    all_hits = exp_hits + inv_hits
    all_hits.sort(key=lambda h: (-h.score, h.id))
    return all_hits[:MAX_HITS]


def format_report(header: str, hits: list[Hit]) -> str:
    lines = [header, ""]
    if not hits:
        lines.append("No experiences or invariants matched. Nothing to retrieve.")
        return "\n".join(lines)

    for hit in hits:
        rec = hit.record
        if hit.kind == "experience":
            lines.append(f"### EXP {hit.id} [{rec.get('scope', {}).get('area', '?')}] — score {hit.score}")
            for reason in hit.reasons:
                lines.append(f"  matched on: {reason}")
            lines.append(f"  rule: {rec.get('correct_rule', '').strip()}")
            lines.append(f"  required_check: {rec.get('required_check', '').strip()}")
        else:
            lines.append(f"### INV {hit.id} [{rec.get('severity', '?')}] — score {hit.score}")
            for reason in hit.reasons:
                lines.append(f"  matched on: {reason}")
            lines.append(f"  statement: {rec.get('statement', '').strip()}")
            proof_status = rec.get("proof_status", "?")
            lines.append(f"  proof_status: {proof_status}")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task_id", nargs="?", help="Task id, e.g. TASK-0002")
    parser.add_argument("--files", nargs="+", default=None, help="Explicit file paths instead of a task id")
    parser.add_argument("--harness-dir", type=Path, default=DEFAULT_HARNESS_DIR)
    args = parser.parse_args()

    if not args.task_id and not args.files:
        parser.error("provide a task id or --files")

    if args.task_id:
        tasks = load_tasks(args.harness_dir)
        task_id = args.task_id if args.task_id.startswith("TASK-") else f"TASK-{args.task_id}"
        task = next((t for t in tasks if t.get("id") == task_id), None)
        if task is None:
            print(f"no task found with id {task_id} under {args.harness_dir / 'tasks'}", file=sys.stderr)
            return 1
        predicted_files = task.get("predicted_files", []) or (args.files or [])
        title = task.get("title", "")
        contracts_touched = task.get("contracts_touched", [])
        header = f"## Retrieved memory for {task_id}: {title}"
    else:
        predicted_files = args.files
        title = ""
        contracts_touched = []
        header = f"## Retrieved memory for files: {', '.join(predicted_files)}"

    hits = retrieve(args.harness_dir, predicted_files, title, contracts_touched)
    print(format_report(header, hits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
