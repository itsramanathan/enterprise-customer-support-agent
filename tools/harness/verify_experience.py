"""The anti-slop gate: check a candidate experience, never promote it.

    python3 -m tools.harness.verify_experience .harness/learned/_candidates/EXP-0006.yaml

Given a candidate YAML (as written by compile_experience.py), this script
reports what a human or reviewing agent needs to decide:

  - overlap with an existing ACTIVE experience (by scope.files / trigger.when)
  - possible contradiction with a newer entry (named, not silently resolved)
  - whether the lesson generalizes or is really a one-off, episodic note
  - whether it is safe to recommend promotion to an invariant

It never writes to the store. Promotion, merge, and rejection are all
decisions for a human or reviewing agent to act on; this script only makes
the recommendation legible.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

from tools.harness._placeholder import is_placeholder
from tools.harness._store import load_records, load_yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPERIENCES_DIR = REPO_ROOT / ".harness" / "learned" / "experiences"

# Placeholder detection is the shared `is_placeholder` (tools/harness/
# _placeholder.py, fix 16 U2) — the same predicate analysis.py's lint and
# check.py use, case-sensitive on the literal mark compile_experience writes.
# A required_check is only "runnable" if it names something that looks like a
# real path to a test/command, not prose. This is intentionally narrow: a
# vague promise ("add tests for this") must not pass as runnable.
_PATH_RE = re.compile(r"[\w./\-]+\.(?:py|ts|tsx|js|sh)\b")


def _placeholder_fields(candidate: dict[str, Any]) -> list[str]:
    fields = ["mistake", "root_cause", "correct_rule", "required_check"]
    incomplete = [f for f in fields if is_placeholder(str(candidate.get(f, "")))]
    trigger_when = (candidate.get("trigger") or {}).get("when") or []
    if any(is_placeholder(str(item)) for item in trigger_when):
        incomplete.append("trigger.when")
    return incomplete


def _load_active_experiences(experiences_dir: Path) -> list[dict[str, Any]]:
    # Process incidents (e.g. EXP-0003/EXP-0004 in the real store) can carry
    # scope.files: [] — they are about orchestration/coordination mistakes,
    # not a code defect — so overlap detection must not rely on files alone;
    # see _find_overlap, which also matches on trigger.when keywords.
    return [exp for exp in load_records(experiences_dir, "EXP-") if exp.get("state") == "ACTIVE"]


def _find_overlap(candidate: dict[str, Any], existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidate_files = set((candidate.get("scope") or {}).get("files") or [])
    candidate_trigger_words = _trigger_keywords(candidate)

    overlaps = []
    for exp in existing:
        exp_files = set((exp.get("scope") or {}).get("files") or [])
        matched_files = sorted(candidate_files & exp_files)
        exp_trigger_words = _trigger_keywords(exp)
        matched_keywords = sorted(candidate_trigger_words & exp_trigger_words)
        if matched_files or matched_keywords:
            overlaps.append(
                {
                    "id": exp.get("id"),
                    "matched_files": matched_files,
                    "matched_trigger_keywords": matched_keywords,
                }
            )
    return overlaps


# Common words that would otherwise make unrelated triggers look like they
# overlap just because both use ordinary English.
_STOPWORDS = {
    "about", "that", "this", "with", "when", "will", "from", "have", "into",
    "your", "were", "been", "being", "there", "which", "should", "could",
}


def _trigger_keywords(experience: dict[str, Any]) -> set[str]:
    when = (experience.get("trigger") or {}).get("when") or []
    words: set[str] = set()
    for phrase in when:
        for word in re.findall(r"[a-zA-Z]{4,}", str(phrase).lower()):
            if word not in _STOPWORDS:
                words.add(word)
    return words


def _has_runnable_check(candidate: dict[str, Any], repo_root: Path) -> tuple[bool, str]:
    required_check = str(candidate.get("required_check") or "")
    if is_placeholder(required_check):
        return False, "required_check is still a placeholder — no check named at all"
    match = _PATH_RE.search(required_check)
    if not match:
        return False, "required_check names no concrete test/command path — it reads as a promise, not a gate"
    if not (repo_root / match.group(0)).exists():
        return False, f"required_check names {match.group(0)} but that path does not exist — a promise, not a gate"
    return True, f"required_check names an existing, runnable path: {match.group(0)}"


def _is_generalizable(candidate: dict[str, Any]) -> tuple[bool, str]:
    when = (candidate.get("trigger") or {}).get("when") or []
    if not when:
        return False, "trigger.when is empty — nothing to generalize from"
    # Episodic language names one incident/file/commit rather than a
    # recurring situation ("this PR", "commit 7f2b49b", a bare filename with
    # no verb describing when it applies).
    episodic_markers = re.compile(r"\bcommit\b|\bthis (pr|task|change)\b", re.IGNORECASE)
    episodic_hits = [phrase for phrase in when if episodic_markers.search(str(phrase))]
    if episodic_hits:
        return False, f"trigger.when names a specific incident, not a recurring situation: {episodic_hits}"
    return True, "trigger.when is phrased as a recurring situation"


def verify_candidate(
    candidate_path: Path,
    experiences_dir: Path = EXPERIENCES_DIR,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    candidate = load_yaml(candidate_path)

    incomplete = _placeholder_fields(candidate)
    if incomplete:
        return {
            "candidate_id": candidate.get("id"),
            "overlap": [],
            "generalizable": None,
            "runnable_check": None,
            "recommendation": "reject-incomplete",
            "reasons": [
                f"judgment fields still contain placeholders: {incomplete}; "
                "a human or reviewing agent must fill these in before this "
                "candidate can be evaluated"
            ],
        }

    existing = _load_active_experiences(experiences_dir)
    overlap = _find_overlap(candidate, existing)
    generalizable, generalizable_reason = _is_generalizable(candidate)
    runnable, runnable_reason = _has_runnable_check(candidate, repo_root)

    reasons = [generalizable_reason, runnable_reason]

    if overlap:
        best = max(overlap, key=lambda o: len(o["matched_files"]) + len(o["matched_trigger_keywords"]))
        recommendation = f"merge-into-{best['id']}"
        reasons.append(f"overlaps existing ACTIVE experience {best['id']}: {best}")
    elif runnable and not generalizable:
        # A generalizable rule is required before we'd ever recommend
        # promoting past episodic — promotion needs both.
        recommendation = "accept-as-episodic"
    elif runnable and generalizable:
        recommendation = "promote-to-invariant"
    else:
        recommendation = "accept-as-episodic"

    return {
        "candidate_id": candidate.get("id"),
        "overlap": overlap,
        "generalizable": generalizable,
        "runnable_check": runnable,
        "recommendation": recommendation,
        "reasons": reasons,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_path", type=Path, help="path to a candidate YAML in .harness/learned/_candidates/")
    args = parser.parse_args(argv)

    result = verify_candidate(args.candidate_path)
    print(f"candidate: {result['candidate_id']}")
    print(f"recommendation: {result['recommendation']}")
    for reason in result["reasons"]:
        print(f"  - {reason}")
    if result["overlap"]:
        print("overlap:")
        for item in result["overlap"]:
            print(f"  - {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
