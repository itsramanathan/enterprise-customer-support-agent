"""Fix 16 U2 (docs/harness-fixes/16-analysis-before-change.md §2 "complete")
— check.py wires `tools/harness/analysis.py::lint_analysis` into the ledger
self-check so an incomplete, skeleton-only, or MISSING analysis record is a
blocking finding rather than something only the `analysis lint` CLI would
ever notice.

  analysis.incomplete   <TASK>: <lint code>: <lint message>   (one per lint finding)
  analysis.incomplete   <TASK>: no analysis file ...          (tier light/full, no file)
  analysis.placeholder  <TASK>: <dotted.path> ...             (any string leaf still
                                                                holding the skeleton
                                                                PLACEHOLDER mark)

Skipped: task record `tier: exempt|cosmetic` (no analysis file by design —
ANALYSIS-SCHEMA.yaml "Applicability"), and `analysis_disposition.kind:
predates` (S3's grandfather disposition; optional field here). `tier`
absent means `full` (S3's default).

The placeholder predicate is defined ONCE in `tools/harness/_placeholder.py`
and imported by analysis.py, verify_experience.py, compile_experience.py and
check.py — previously analysis.py and verify_experience.py each carried
their own (and disagreed on case). It is case-sensitive on the literal
`PLACEHOLDER` token both skeletons write: `.harness/tasks/TASK-0009.
analysis.yaml` legitimately says "placeholder detection" in prose.

Every test builds a fixture `.harness` tree in `tmp_path`; none reads the
real ledger.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from tests.invariants._discovery import CANONICAL_CATEGORIES
from tools.harness import analysis, check, compile_experience, verify_experience


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _task(task_id: str = "TASK-0004", **overrides) -> dict:
    body = {"id": task_id, "phase": 2, "status": "verified", "gates": {}}
    body.update(overrides)
    return body


def _clean_analysis(task_id: str = "TASK-0004", **overrides) -> dict:
    doc = {
        "id": task_id,
        "tier": "full",
        "kind": "feature",
        "why": {
            "statement": "the retry loop never backs off, hammering a downed dependency",
            "evidence": ["docs/harness-fixes/16-analysis-before-change.md"],
            "reproduction": None,
        },
        "class": "every outbound retry loop must use exponential backoff",
        "impact": {
            "sites": [{"path": "tools/harness/review.py", "role": "primary", "in_scope": True}],
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0012"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "route every retry loop through one shared backoff helper",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
        "created_at": "2026-08-27T00:00:00Z",
        "updated_at": "2026-08-27T00:00:00Z",
    }
    doc.update(overrides)
    return doc


def _ids(findings: list, check_id: str) -> list:
    return [f for f in findings if f.check_id == check_id]


# --- unit: check_analysis_completeness --------------------------------------------


def test_full_tier_task_without_analysis_file_is_incomplete() -> None:
    findings = check.check_analysis_completeness([_task(tier="full")], {})

    hits = _ids(findings, "analysis.incomplete")
    assert len(hits) == 1, findings
    assert hits[0].blocking
    assert hits[0].record == "TASK-0004"
    assert "no analysis file" in hits[0].message


def test_absent_tier_defaults_to_full_and_requires_an_analysis_file() -> None:
    """S3's SCHEMA default: `tier` absent means `full`. Every task recorded
    before fix 16 has no `tier` key — they must NOT slip through as exempt."""
    findings = check.check_analysis_completeness([_task()], {})

    assert _ids(findings, "analysis.incomplete"), findings


def test_exempt_and_cosmetic_tiers_need_no_analysis_file() -> None:
    tasks = [_task("TASK-0001", tier="exempt"), _task("TASK-0002", tier="cosmetic")]

    assert check.check_analysis_completeness(tasks, {}) == []


def test_predates_disposition_skips_the_task_even_with_a_dirty_analysis() -> None:
    task = _task(analysis_disposition={"kind": "predates", "reason": "landed before fix16 U3"})
    dirty = _clean_analysis(**{"class": "PLACEHOLDER — the general pattern"})

    assert check.check_analysis_completeness([task], {"TASK-0004": dirty}) == []
    assert check.check_analysis_completeness([task], {}) == []


def test_a_disposition_of_another_kind_does_not_skip() -> None:
    """Only `kind: predates` is a grandfather; an unknown kind must not
    silently exempt a task (fail-closed — S3's schema check names the vocab)."""
    task = _task(analysis_disposition={"kind": "whatever", "reason": "x"})

    assert _ids(check.check_analysis_completeness([task], {}), "analysis.incomplete")


def test_each_lint_finding_becomes_a_blocking_incomplete_finding_carrying_its_code() -> None:
    doc = _clean_analysis()
    doc["impact"]["sites"] = []  # sites_empty (sole_instance is False)
    doc["impact"]["adrs"] = []  # full_missing_adrs

    findings = check.check_analysis_completeness([_task()], {"TASK-0004": doc})

    hits = _ids(findings, "analysis.incomplete")
    expected_codes = {f.code for f in analysis.lint_analysis(doc)}
    assert expected_codes == {"sites_empty", "full_missing_adrs"}
    assert {h.message.split(":", 1)[0] for h in hits} == expected_codes, findings
    assert all(h.blocking and h.record == "TASK-0004" for h in hits)


def test_placeholder_anywhere_in_the_document_is_a_blocking_placeholder_finding_naming_the_path() -> None:
    """lint_analysis only inspects the prose fields it knows about; the
    placeholder walk covers EVERY string leaf — here a site's `reason`
    and an evidence list item, neither of which lint reads."""
    doc = _clean_analysis()
    doc["impact"]["sites"].append(
        {"path": "tools/harness/gate.py", "role": "sibling", "in_scope": False, "reason": "PLACEHOLDER — why not"}
    )
    doc["why"]["evidence"].append("PLACEHOLDER — a link")

    findings = check.check_analysis_completeness([_task()], {"TASK-0004": doc})

    assert analysis.lint_analysis(doc) == []  # lint alone is blind to both
    hits = _ids(findings, "analysis.placeholder")
    assert {h.message.split(" ", 1)[0] for h in hits} == {"impact.sites[1].reason", "why.evidence[1]"}, findings
    assert all(h.blocking and h.record == "TASK-0004" for h in hits)


def test_lowercase_placeholder_in_prose_is_not_a_placeholder() -> None:
    """The real TASK-0009.analysis.yaml says "placeholder detection" in its
    `why.statement` — prose ABOUT placeholders. The mark is the literal
    upper-case token the skeleton writes, nothing looser."""
    doc = _clean_analysis()
    doc["why"]["statement"] = "wires fix 16's placeholder detection into check.py"

    findings = check.check_analysis_completeness([_task()], {"TASK-0004": doc})

    assert findings == []


def test_clean_analysis_produces_no_findings() -> None:
    assert check.check_analysis_completeness([_task()], {"TASK-0004": _clean_analysis()}) == []


def test_skeleton_as_written_by_new_is_both_incomplete_and_placeholder() -> None:
    """The exact artifact `analysis new` writes must never pass check.py
    unedited — every skeleton field is a PLACEHOLDER."""
    doc = analysis.build_skeleton("TASK-0004", tier="full", kind="defect")

    findings = check.check_analysis_completeness([_task()], {"TASK-0004": doc})

    placeholder_paths = {h.message.split(" ", 1)[0] for h in _ids(findings, "analysis.placeholder")}
    assert {"why.statement", "why.reproduction", "class", "strategy"} <= placeholder_paths, findings
    assert _ids(findings, "analysis.incomplete"), findings


# --- wiring: load_ledger exposes analyses; run_all reports them --------------------


def _fixture_harness(tmp_path: Path, *, task: dict, analysis_doc: dict | None) -> Path:
    harness_dir = tmp_path / ".harness"
    _write_yaml(
        harness_dir / "tasks" / "SCHEMA.yaml",
        {
            "vocabularies": {
                "status": ["proposed", "gated", "verified", "complete", "abandoned"],
                "gate_status": ["pending", "pass", "fail", "skipped"],
                # Fix 16 (S3) vocabularies — a `tier: exempt` fixture task
                # against a schema lacking `vocabularies.tier` is vacuous.
                "tier": ["exempt", "cosmetic", "light", "full"],
                "gate_scope": ["full", "localized"],
                "analysis_disposition_kind": ["predates"],
            }
        },
    )
    _write_yaml(harness_dir / "tasks" / f"{task['id']}.yaml", task)
    if analysis_doc is not None:
        _write_yaml(harness_dir / "tasks" / f"{task['id']}.analysis.yaml", analysis_doc)
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    _write_yaml(
        harness_dir / "learned" / "repo-model" / "index.yaml",
        {"discovery_categories": {category: {"present": False} for category in CANONICAL_CATEGORIES}},
    )
    (harness_dir / "attestation-paths.yaml").write_text("version: 1\npatterns: []\n", encoding="utf-8")
    return harness_dir


def test_load_ledger_exposes_analysis_records_keyed_by_task_id(tmp_path: Path) -> None:
    harness_dir = _fixture_harness(tmp_path, task=_task(), analysis_doc=_clean_analysis())

    records, findings = check.load_ledger(harness_dir)

    assert findings == []
    assert "analyses" in records, sorted(records)
    assert set(records["analyses"]) == {"TASK-0004"}
    assert records["analyses"]["TASK-0004"]["class"] == _clean_analysis()["class"]
    # The analysis record must NOT be mistaken for a task record.
    assert [t["id"] for t in records["tasks"]] == ["TASK-0004"]


def test_run_all_reports_a_task_without_an_analysis_file(tmp_path: Path) -> None:
    harness_dir = _fixture_harness(tmp_path, task=_task(), analysis_doc=None)

    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=(("CLAUDE.md", "X.md"),))

    hits = _ids(findings, "analysis.incomplete")
    assert hits and hits[0].record == "TASK-0004" and "no analysis file" in hits[0].message, findings


def test_run_all_reports_placeholders_in_an_existing_analysis_file(tmp_path: Path) -> None:
    doc = _clean_analysis(**{"class": "PLACEHOLDER — the general pattern this change belongs to"})
    harness_dir = _fixture_harness(tmp_path, task=_task(), analysis_doc=doc)

    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=(("CLAUDE.md", "X.md"),))

    assert _ids(findings, "analysis.placeholder"), findings
    assert _ids(findings, "analysis.incomplete"), findings  # lint's placeholder_field, wrapped


def test_run_all_is_silent_for_a_clean_analysis_and_for_a_predates_task(tmp_path: Path) -> None:
    # `predicted_files` mirrors the analysis's in-scope site: S5's
    # `analysis.predicted_files_drift` (fix 16 U5) otherwise — correctly —
    # reports the task, and this fixture claims to be clean end to end.
    clean = _fixture_harness(
        tmp_path / "a",
        task=_task(predicted_files=["tools/harness/review.py"]),
        analysis_doc=_clean_analysis(),
    )
    grandfathered = _fixture_harness(
        tmp_path / "b",
        task=_task(analysis_disposition={"kind": "predates", "reason": "landed before fix16 U3"}),
        analysis_doc=None,
    )

    for harness_dir, root in ((clean, tmp_path / "a"), (grandfathered, tmp_path / "b")):
        findings = check.run_all(harness_dir, write=False, repo_root=root, doc_pointers=(("CLAUDE.md", "X.md"),))
        # S3 (fix 16 U3) deliberately prints a NON-blocking `analysis.predates`
        # WARN for every dispositioned task ("a waiver never goes quiet",
        # mirroring commits.migrated) — silence here means no BLOCKING
        # analysis.* finding.
        assert not [f for f in findings if f.blocking and f.check_id.startswith("analysis.")], findings
        assert not [f for f in findings if f.check_id in {"analysis.incomplete", "analysis.placeholder"}], findings


# --- one placeholder predicate, shared by every tool that writes or reads the mark ----


def test_placeholder_predicate_is_one_shared_function() -> None:
    from tools.harness import _placeholder

    assert analysis.is_placeholder is _placeholder.is_placeholder
    assert verify_experience.is_placeholder is _placeholder.is_placeholder
    assert compile_experience.PLACEHOLDER_MARK == _placeholder.PLACEHOLDER_MARK
    assert _placeholder.PLACEHOLDER_MARK in analysis.build_skeleton("TASK-0004", tier="full", kind="feature")["class"]


def test_shared_predicate_agrees_across_analysis_lint_and_experience_verification() -> None:
    """Behavioural sibling of the identity test: the same input classifies
    identically through analysis.py's lint and verify_experience.py's
    field scan — no tool has a private notion of 'placeholder' any more."""
    from tools.harness._placeholder import is_placeholder, placeholder_paths

    assert is_placeholder("PLACEHOLDER — fill me in")
    assert not is_placeholder("about placeholder detection")  # prose, lowercase
    assert not is_placeholder(None)
    assert not is_placeholder(["PLACEHOLDER"])  # only string leaves; lists are walked by placeholder_paths

    assert placeholder_paths({"a": {"b": ["x", "PLACEHOLDER"]}, "c": "PLACEHOLDER"}) == ["a.b[1]", "c"]

    doc = _clean_analysis(**{"class": "PLACEHOLDER — the general pattern"})
    assert {f.code for f in analysis.lint_analysis(doc)} == {"placeholder_field"}
    candidate = {"mistake": "PLACEHOLDER — what went wrong?", "root_cause": "real", "correct_rule": "real"}
    assert verify_experience._placeholder_fields(candidate) == ["mistake"]
    candidate["mistake"] = "a placeholder-shaped but real sentence"
    assert verify_experience._placeholder_fields(candidate) == []
