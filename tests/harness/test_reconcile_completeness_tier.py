"""Batch integration X1 / X2 (2026-09-05): `check_analysis_completeness` reads the
tier through the ONE shared resolver, and a light defect's two ids name one cause.

X1 — S2's completeness rule read `task.get("tier")` raw while every other tier
rule (R-B / S6) goes through `_effective_tier` (`_declared_tier`: stripped,
case-folded, non-string -> full). The class: two readers of one field that
disagree on a padded or mis-cased value. `Cosmetic` is refused by
`schema.tier` (blocking) — that finding owns the spelling; the completeness
rule must read the tier the record NAMES, not add a second, false
"no analysis file" line for a task that owes none. Fail-closed side kept: the
record-level tier decides whether a file is owed — an analysis file's OWN
`tier: cosmetic` cannot exempt the record from having one (the file is the
thing being exempted), so the resolver is called on the task record alone.

X2 — a `kind: defect` analysis declared `light` is reported by two ids:
lint's `defect_tier_not_full` (wrapped as `analysis.incomplete`, U2) and the
one emitter `analysis.tier_understated` (R-B). Both stay (they guard different
records: the file's own consistency vs the declared tier); the
tier_understated message names the lint code so a reader sees ONE cause.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.harness.test_reconcile_tier_understated import TASK_ID, _ledger, _repo
from tools.harness import check
from tools.harness._yaml import load_strict_file as load_yaml

SCHEMA = {
    "vocabularies": {
        "status": ["proposed", "in-progress", "gated", "verified", "complete", "abandoned"],
        "gate_status": ["pending", "pass", "fail", "skipped"],
        "tier": ["exempt", "cosmetic", "light", "full"],
    }
}


def _task(tier: Any) -> dict[str, Any]:
    return {"id": "TASK-0042", "status": "verified", "commits": ["deadbeef"], "tier": tier}


def _completeness(task: dict[str, Any], analyses: dict[str, dict[str, Any]] | None = None) -> list[check.Finding]:
    return check.check_analysis_completeness([task], analyses or {})


# --- X1: one tier reader --------------------------------------------------------------------


def test_a_mis_cased_no_file_tier_is_schema_tier_not_a_second_no_analysis_file_line() -> None:
    task = _task("Cosmetic")
    schema = [f for f in check.check_schema_conformance(SCHEMA, [task]) if f.check_id == "schema.tier"]
    assert schema and all(f.blocking for f in schema), schema  # the spelling is refused HERE
    assert check._effective_tier(task) == "cosmetic"
    assert _completeness(task) == []  # ...not reported a second time as an owed file


def test_a_padded_no_file_tier_owes_no_analysis_file() -> None:
    task = _task(" exempt ")
    assert check._effective_tier(task) == "exempt"
    assert _completeness(task) == []


def test_a_non_string_tier_owes_a_file_and_the_hint_names_the_effective_tier() -> None:
    task = _task(3)
    findings = _completeness(task)
    assert [(f.check_id, f.blocking) for f in findings] == [("analysis.incomplete", True)]
    assert "--tier full" in findings[0].message, findings[0].message


def test_an_analysis_files_own_no_file_tier_never_exempts_the_record(tmp_path: Path) -> None:
    """Record says nothing (-> full); the file says `tier: cosmetic`. The file is
    still linted (`tier_carries_no_file`) — the resolver's analysis fallback is
    for the rules that judge the file, not for whether the file is owed."""
    task = {"id": "TASK-0042", "status": "verified", "commits": ["deadbeef"]}
    doc = {"id": "TASK-0042", "tier": "cosmetic", "kind": "feature"}
    codes = [f.message.split(":")[0] for f in _completeness(task, {"TASK-0042": doc}) if f.check_id == "analysis.incomplete"]
    assert "tier_carries_no_file" in codes, codes


# --- X2: a light defect's two ids name one cause -----------------------------------------------


def test_a_light_defects_tier_understated_message_names_the_lint_code(tmp_path: Path) -> None:
    repo, commits = _repo(tmp_path, ["src/pkg/a.py"])
    harness_dir = _ledger(repo, commits, ["src/pkg/a.py"], kind="defect", task_tier="light", analysis_tier="light")
    task = dict(load_yaml(harness_dir / "tasks" / f"{TASK_ID}.yaml"))
    doc = dict(load_yaml(harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml"))

    incomplete = [f for f in check.check_analysis_completeness([task], {TASK_ID: doc}, harness_dir) if f.check_id == "analysis.incomplete"]
    assert any(f.message.startswith("defect_tier_not_full:") for f in incomplete), incomplete

    understated = check.check_analysis_tier_understated([task], harness_dir, repo_root=repo)
    assert [(f.check_id, f.blocking) for f in understated] == [("analysis.tier_understated", True)]
    message = understated[0].message
    assert "analysis.incomplete" in message and "defect_tier_not_full" in message, message
