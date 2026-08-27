"""Fix 02 §2/§3 — check.py's mechanical validation of the discovery-category
declaration and coverage. Two checks:

`check_discovery_declaration` — every key in CANONICAL_CATEGORIES must
appear, exactly once, in `.harness/learned/repo-model/index.yaml`'s
`discovery_categories` block: `discovery.category_undeclared` for a missing
key, `discovery.category_unknown` for an extra one.

`check_discovery_coverage` — a `present: true` category with no ACTIVE
invariant listing it in `covers` is `discovery.uncovered_category`; an
invariant's `covers` naming an unknown category is `discovery.category_
unknown` (same id as the declaration-side check — it's the same defect,
"names something outside the canonical set"); an invariant's `covers`
naming a category that IS canonical but declared `present: false` is
`discovery.covers_absent_category` (a proof over an empty set).

Uses a temp `.harness` fixture, never the real ledger.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from tools.harness import check

ALL_CATEGORIES = (
    "api_routes",
    "page_routes",
    "repository_classes",
    "migrations",
    "persistent_entities",
    "audit_events",
    "authorization_decisions",
    "status_enums",
    "provider_adapters",
    "background_jobs",
    "scheduled_work",
    "queue_consumers",
    "cross_service_calls",
    "idempotency_boundaries",
    "provenance_flows",
)


def _write_yaml(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _full_declaration(**overrides: dict) -> dict:
    decl = {c: {"present": False} for c in ALL_CATEGORIES}
    decl.update(overrides)
    return decl


def test_missing_category_is_undeclared(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    decl = _full_declaration()
    del decl["provenance_flows"]
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": decl})

    findings = check.check_discovery_declaration(harness_dir, repo_root=tmp_path)

    assert any(
        f.check_id == "discovery.category_undeclared" and f.record == "provenance_flows" for f in findings
    )


def test_extra_category_is_unknown(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    decl = _full_declaration(**{"not_a_real_category": {"present": False}})
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": decl})

    findings = check.check_discovery_declaration(harness_dir, repo_root=tmp_path)

    assert any(f.check_id == "discovery.category_unknown" and f.record == "not_a_real_category" for f in findings)


def test_clean_declaration_produces_no_declaration_findings(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": _full_declaration()})

    findings = check.check_discovery_declaration(harness_dir, repo_root=tmp_path)

    assert findings == []


def test_missing_index_yaml_is_undeclared(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    findings = check.check_discovery_declaration(harness_dir, repo_root=tmp_path)
    assert any(f.check_id == "discovery.category_undeclared" for f in findings)


def test_present_true_category_with_no_covering_invariant_is_uncovered(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    decl = _full_declaration(**{"audit_events": {"present": True}})
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": decl})

    findings = check.check_discovery_coverage([], harness_dir, repo_root=tmp_path)

    assert any(f.check_id == "discovery.uncovered_category" and f.record == "audit_events" for f in findings)


def test_covers_naming_unknown_category_is_flagged(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": _full_declaration()})
    invariants = [{"id": "INV-X-0001", "state": "ACTIVE", "covers": ["not_a_real_category"]}]

    findings = check.check_discovery_coverage(invariants, harness_dir, repo_root=tmp_path)

    assert any(f.check_id == "discovery.category_unknown" and "INV-X-0001" in f.record for f in findings)


def test_covers_naming_absent_category_is_flagged(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    # audit_events left at present: false (the _full_declaration default).
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": _full_declaration()})
    invariants = [{"id": "INV-X-0001", "state": "ACTIVE", "covers": ["audit_events"]}]

    findings = check.check_discovery_coverage(invariants, harness_dir, repo_root=tmp_path)

    assert any(f.check_id == "discovery.covers_absent_category" and "INV-X-0001" in f.record for f in findings)


def test_covered_present_category_produces_no_coverage_findings(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    decl = _full_declaration(**{"audit_events": {"present": True}})
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": decl})
    invariants = [{"id": "INV-X-0001", "state": "ACTIVE", "covers": ["audit_events"]}]

    findings = check.check_discovery_coverage(invariants, harness_dir, repo_root=tmp_path)

    assert findings == []


def test_non_active_invariant_does_not_count_as_covering(tmp_path: Path) -> None:
    """A `covers` entry on a non-ACTIVE (e.g. SUPERSEDED) invariant must not
    silently satisfy coverage — the category still reads as uncovered."""
    harness_dir = tmp_path / ".harness"
    decl = _full_declaration(**{"audit_events": {"present": True}})
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", {"discovery_categories": decl})
    invariants = [{"id": "INV-X-0001", "state": "SUPERSEDED", "covers": ["audit_events"]}]

    findings = check.check_discovery_coverage(invariants, harness_dir, repo_root=tmp_path)

    assert any(f.check_id == "discovery.uncovered_category" and f.record == "audit_events" for f in findings)


def test_check_discovery_functions_are_wired_into_run_all() -> None:
    import inspect

    source = inspect.getsource(check.run_all)
    assert "check_discovery_declaration" in source
    assert "check_discovery_coverage" in source
