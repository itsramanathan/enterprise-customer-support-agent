"""Offline tests for tools/harness/retrieve.py against fixture YAML in tmp_path.

Never touches the real .harness/ store, so these don't break when the real
memories change.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from tools.harness import retrieve


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _make_experience(harness_dir: Path, exp_id: str, *, files: list[str], when: list[str], state: str) -> None:
    _write_yaml(
        harness_dir / "learned" / "experiences" / f"{exp_id}.yaml",
        {
            "id": exp_id,
            "scope": {"repo": "test", "area": "test-area", "files": files},
            "trigger": {"when": when},
            "mistake": "something went wrong",
            "root_cause": "a cause",
            "correct_rule": f"the rule for {exp_id}",
            "required_check": f"the check for {exp_id}",
            "confidence": "high",
            "state": state,
        },
    )


def _make_invariant(harness_dir: Path, inv_id: str, *, derived_from: list[str], state: str) -> None:
    _write_yaml(
        harness_dir / "learned" / "invariants" / f"{inv_id}.yaml",
        {
            "id": inv_id,
            "statement": f"statement for {inv_id}",
            "severity": "critical",
            "derived_from": derived_from,
            "proof_status": "passing",
            "state": state,
        },
    )


def test_retrieval_matches_on_directory_prefix(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0001",
        files=["frontend/src/lib/auth/session.ts"],
        when=["about to touch auth"],
        state="ACTIVE",
    )

    hits = retrieve.retrieve(
        harness_dir,
        predicted_files=["frontend/src/lib/auth/session.ts"],
        title="",
        contracts_touched=[],
    )

    assert len(hits) == 1
    assert hits[0].id == "EXP-0001"
    assert any("path overlap" in r for r in hits[0].reasons)


def test_retrieval_excludes_non_active_entries(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0002",
        files=["frontend/src/lib/auth/session.ts"],
        when=[],
        state="SUPERSEDED",
    )
    _make_invariant(harness_dir, "INV-0001", derived_from=["EXP-0002"], state="STALE")

    hits = retrieve.retrieve(
        harness_dir,
        predicted_files=["frontend/src/lib/auth/session.ts"],
        title="",
        contracts_touched=[],
    )

    assert hits == []


def test_retrieval_includes_invariant_derived_from_matched_experience(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0003",
        files=["docker-compose.yml"],
        when=["editing a shared config file"],
        state="ACTIVE",
    )
    _make_invariant(harness_dir, "INV-0002", derived_from=["EXP-0003"], state="ACTIVE")

    hits = retrieve.retrieve(
        harness_dir, predicted_files=["docker-compose.yml"], title="", contracts_touched=[]
    )

    ids = {h.id for h in hits}
    assert ids == {"EXP-0003", "INV-0002"}


def test_retrieval_finds_process_incidents_with_no_scoped_files(tmp_path: Path) -> None:
    """EXP-0003/EXP-0004-shaped records: scope.files == [] (process incidents,
    not tied to any file) must still surface via trigger.when keyword overlap,
    and must not raise on the empty scope.files list during path matching."""
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0005",
        files=[],
        when=["multiple agents editing the same shared config file"],
        state="ACTIVE",
    )

    hits = retrieve.retrieve(
        harness_dir,
        predicted_files=["docker-compose.yml"],
        title="agents shared config coordination",
        contracts_touched=[],
    )

    assert len(hits) == 1
    assert hits[0].id == "EXP-0005"
    assert any("keyword overlap" in r for r in hits[0].reasons)
    assert not any("path overlap" in r for r in hits[0].reasons)


def test_retrieval_reports_honestly_when_nothing_matches(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    _make_experience(
        harness_dir,
        "EXP-0004",
        files=["backend/unrelated/module.py"],
        when=["something unrelated"],
        state="ACTIVE",
    )

    hits = retrieve.retrieve(
        harness_dir, predicted_files=["frontend/other/file.ts"], title="", contracts_touched=[]
    )
    report = retrieve.format_report("## Retrieved memory for --files", hits)

    assert hits == []
    assert "No experiences or invariants matched" in report
