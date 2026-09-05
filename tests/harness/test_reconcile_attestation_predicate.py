"""R-A (batch integration, 2026-09-05): ONE predicate decides whether a
`reviewer_attestation` block is hand-written.

Wave 1 landed three readers of the same block with three different
opinions:

- U1's `lint_analysis` fired `attestation.hand_written` on ANY non-null
  block ("must be null at lint time");
- S3 added a `attestation_must_be_null=False` switch so its ancestor-sha
  read could lint an attested document;
- P-U6's `review.py --attest-analysis` filtered that one finding code out
  of its lint-dirty refusal so re-attestation stays possible;
- S2's `check_analysis_completeness` wrapped every lint finding as blocking
  `analysis.incomplete` — so the moment P-U6 writes an attestation, every
  correctly attested analysis in the ledger turns blocking.

The rule now: hand-written = the block is present but NOT the shape
`review.py --attest-analysis` writes (`reviewer` non-blank, `head_sha` a
full git object id, `agreed` a bool, `notes` str-or-null, no other keys).
All-null is the skeleton and is fine. Every reader calls plain
`lint_analysis(doc)`; there is no switch and no per-caller filter.

Every test builds its own throwaway repo / ledger under tmp_path; none
reads the real ledger.
"""

from __future__ import annotations

import inspect
import subprocess
from pathlib import Path
from typing import Any

import yaml

from tests.invariants._discovery import CANONICAL_CATEGORIES
from tools.harness import analysis, check, review
from tools.harness._store import load_yaml, write_yaml_atomic

TASK_ID = "TASK-0042"
AGENT = "impl-agent"
REVIEWER = "independent-reviewer"


# --- fixtures -------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "seed")
    return repo


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _analysis_doc(*, attestation: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": TASK_ID,
        "tier": "full",
        "kind": "feature",
        "why": {
            "statement": "the retry loop never backs off, hammering a downed dependency",
            "evidence": ["docs/x.md"],
            "reproduction": None,
        },
        "class": "every outbound retry loop must use exponential backoff",
        "impact": {
            "sites": [{"path": "src/x.py", "role": "primary", "in_scope": True}],
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0001"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "route every retry loop through one shared backoff helper",
        "reviewer_attestation": attestation
        if attestation is not None
        else {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
        "created_at": "2026-09-04T00:00:00Z",
        "updated_at": "2026-09-04T00:00:00Z",
    }


def _task(commits: list[str], **overrides: Any) -> dict[str, Any]:
    task: dict[str, Any] = {
        "id": TASK_ID,
        "phase": 2,
        "status": "complete",
        "agent": AGENT,
        "predicted_files": ["src/x.py"],
        "commits": commits,
        "gates": {},
    }
    task.update(overrides)
    return task


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _ledger(repo: Path, task: dict[str, Any], analysis_doc: dict[str, Any] | None) -> Path:
    """A run_all-capable `.harness` INSIDE the repo (so S3 can address the
    analysis path at an ancestor sha)."""
    harness_dir = repo / ".harness"
    _write_yaml(
        harness_dir / "tasks" / "SCHEMA.yaml",
        {
            "vocabularies": {
                "status": ["proposed", "in-progress", "gated", "verified", "complete", "abandoned"],
                "gate_status": ["pending", "pass", "fail", "skipped"],
                "tier": ["exempt", "cosmetic", "light", "full"],
                "gate_scope": ["full", "localized"],
                "analysis_disposition_kind": ["predates"],
            }
        },
    )
    _write_yaml(harness_dir / "tasks" / f"{TASK_ID}.yaml", task)
    if analysis_doc is not None:
        write_yaml_atomic(harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml", analysis_doc)
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    _write_yaml(
        harness_dir / "learned" / "repo-model" / "index.yaml",
        {"discovery_categories": {category: {"present": False} for category in CANONICAL_CATEGORIES}},
    )
    (harness_dir / "attestation-paths.yaml").write_text("version: 1\npatterns: []\n", encoding="utf-8")
    return harness_dir


def _attest(repo: Path, **kwargs: Any) -> review.ReviewResult:
    """The ONE sanctioned writer — P-U6's `review.py --attest-analysis`."""
    return review.write_attestation(
        TASK_ID, REVIEWER, cwd=repo, tasks_dir=repo / ".harness" / "tasks", **kwargs
    )


def _codes(findings: list[analysis.Finding]) -> list[str]:
    return [f.code for f in findings]


# --- the rule ---------------------------------------------------------------------


def test_an_attestation_written_by_review_py_lints_clean_and_is_not_incomplete(tmp_path: Path) -> None:
    """The block P-U6's writer produces IS the well-formed shape: plain
    `lint_analysis` reports nothing about it, and S2's wrapper therefore
    emits zero `analysis.incomplete` for the task."""
    repo = _init_repo(tmp_path)
    task = _task([], status="in-progress")
    _ledger(repo, task, _analysis_doc())
    _commit_all(repo, "task + analysis")

    result = _attest(repo)
    assert result.ok, result.message
    doc = load_yaml(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml")
    assert doc["reviewer_attestation"]["agreed"] is True  # the writer did write

    assert analysis.lint_analysis(doc) == [], [str(f) for f in analysis.lint_analysis(doc)]
    assert check.check_analysis_completeness([task], {TASK_ID: doc}) == []


def test_lint_analysis_has_one_rule_set_and_no_attestation_switch() -> None:
    """S3's `attestation_must_be_null` switch is gone: the shape predicate
    makes it unnecessary, and a switch every caller must remember to flip
    is exactly how S2 came to flag every attested analysis."""
    params = inspect.signature(analysis.lint_analysis).parameters
    assert "attestation_must_be_null" not in params, sorted(params)


def test_review_py_refuses_to_attest_over_a_hand_typed_malformed_block(tmp_path: Path) -> None:
    """P-U6 filtered `attestation.hand_written` out of its lint-dirty
    refusal (so re-attestation works). With the shape predicate the filter
    is gone: a well-formed prior attestation lints clean (re-attestation
    still works — P-U6's own test), while a hand-typed block that is NOT
    the writer's shape is a dirty analysis and is refused like any other."""
    repo = _init_repo(tmp_path)
    hand_typed = {"reviewer": "someone", "head_sha": "abc123", "agreed": True, "notes": None}
    _ledger(repo, _task([], status="in-progress"), _analysis_doc(attestation=hand_typed))
    _commit_all(repo, "task + hand-typed attestation")

    result = _attest(repo)
    assert not result.ok, result.message
    assert "attestation.hand_written" in result.message, result.message
    # nothing written
    doc = load_yaml(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml")
    assert doc["reviewer_attestation"] == hand_typed


def test_s2_and_s3_agree_on_an_attested_analysis_through_run_all(tmp_path: Path) -> None:
    """End to end: analysis committed -> attested by review.py and
    committed -> implementation commit. S3's entailment holds (attested at
    first^) AND S2 reports nothing incomplete — zero blocking analysis.*
    findings from the whole check."""
    repo = _init_repo(tmp_path)
    task = _task([], status="in-progress")
    harness_dir = _ledger(repo, task, _analysis_doc())
    _commit_all(repo, "analysis")
    assert _attest(repo).ok
    _commit_all(repo, "attest")
    (repo / "src").mkdir()
    (repo / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
    impl = _commit_all(repo, "impl")
    _write_yaml(harness_dir / "tasks" / f"{TASK_ID}.yaml", _task([impl]))

    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    blocking = [f for f in findings if f.blocking and f.check_id.startswith("analysis.")]
    assert blocking == [], [str(f) for f in blocking]


# --- the predicate itself (guards; pass at GREEN) --------------------------------


def _writer_block(**overrides: Any) -> dict[str, Any]:
    block: dict[str, Any] = {
        "reviewer": REVIEWER,
        "head_sha": "0123456789abcdef0123456789abcdef01234567",
        "agreed": True,
        "notes": None,
    }
    block.update(overrides)
    return block


def test_every_hand_typed_shape_is_named_and_the_writer_shape_is_not() -> None:
    assert analysis.attestation_hand_written_reason(_writer_block()) is None
    assert analysis.attestation_hand_written_reason(_writer_block(agreed=False, notes="disagree: x")) is None
    assert analysis.attestation_hand_written_reason(
        {"reviewer": None, "head_sha": None, "agreed": None, "notes": None}
    ) is None  # the skeleton
    hand_typed = {
        "short sha": _writer_block(head_sha="abc123"),
        "no sha": _writer_block(head_sha=None),
        "agreed as a word": _writer_block(agreed="yes"),
        "blank reviewer": _writer_block(reviewer="  "),
        "extra key": {**_writer_block(), "signed": True},
        "notes not text": _writer_block(notes=["a"]),
    }
    for label, block in hand_typed.items():
        reason = analysis.attestation_hand_written_reason(block)
        assert reason, label
        doc = _analysis_doc(attestation=block)
        assert "attestation.hand_written" in _codes(analysis.lint_analysis(doc)), label
    # A non-mapping block: the predicate names it, and lint reports it as the
    # shape walker's `field_not_mapping` (the container type is that walker's
    # to name; the block is then read as the skeleton) — dirty either way.
    assert analysis.attestation_hand_written_reason("yes")
    doc = _analysis_doc()
    doc["reviewer_attestation"] = "yes"
    assert "field_not_mapping" in _codes(analysis.lint_analysis(doc))
