"""[S7] `proof_ids.mismatch` — the frozen proof ids a task restates in
several places must agree.

Origin: `.harness/briefs/TASK-0016.endgame-carryforwards.md` item 8. The
frozen proof ids for TASK-0016 are restated in four places (overview brief
§5, contracts §16.8, `TASK-0016.risk.yaml`, `TASK-0016.subtasks.yaml`) and
subtask .1 found a REAL duplicate by hand: one claim written as two risk
rows under two different test titles, only one of which was in §16.8.
`risk.py verify` compares risk ↔ CODE (the cited test collects and passes),
so a test that exists under an unfrozen title passes verify — nothing
compared the restatements to each other.

What was inspected before deriving the rule (A2 in the batch brief):
- contracts `### 16.8 Proofs this amendment binds` is the only "Proofs"
  subsection with parseable ids (fenced blocks of pytest nodeids, Playwright
  titles and bare vitest file paths); §11.5–§15.12 are prose.
- risk `surfaces[].evidence[].proof` is one id string per row (null on
  `deferred` rows).
- the sidecar's `subtasks[].proof` is a mixed evidence log: nodeids, bare
  file paths, and prose. It never restates e2e titles (the browser_qa gate
  record is that evidence), and a subtask may legitimately prove more than
  was frozen. So the sidecar leg is ⊆ on test-level ids, not equality.

Every test here drives the rule through `check.run_all` over a fixture tree
in `tmp_path` (never the real ledger — see test_gate_does_not_read_the_
ledger.py), so at RED they fail by ASSERTION on an empty finding list, not
by AttributeError on a function that does not exist yet.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest
import yaml

from tests.invariants._discovery import CANONICAL_CATEGORIES
from tools.harness import check

CHECK_ID = "proof_ids.mismatch"

PYTEST_A = "tests/api/test_thing.py::test_alpha"
PYTEST_B = "tests/api/test_thing.py::test_beta"
E2E_A = "e2e/tests/journey.spec.ts::a viewer cannot bulk disable"
VITEST_FILE = "frontend/src/lib/widget.test.ts"
VITEST_TITLE = f"{VITEST_FILE}::never emits NaN (end to end)"


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _contracts_doc(frozen_lines: list[str] | None, *, task_id: str = "TASK-0016") -> str:
    """A contracts file in the real doc's shape: the amendment for
    `task_id` is NOT the last section, another amendment (a different
    task) follows it, and a `Proofs this amendment binds` subsection
    carries the frozen ids in fenced blocks — or prose only when
    `frozen_lines` is None."""
    if frozen_lines is None:
        proofs = "Editor 202 on train, viewer 403, non-member 404 (api); browser journey (headed).\n"
    else:
        proofs = "Frozen here so every subtask creates tests with exactly these ids:\n\n```\n"
        proofs += "\n".join(frozen_lines) + "\n```\n"
    return (
        "# Contracts\n\n"
        "## 15. Amendment (2026-08-30, TASK-0015): something earlier\n\n"
        "### 15.1 Body\n\ntext\n\n"
        "### 15.12 Proofs this amendment binds\n\nprose only here.\n\n"
        f"## 16. Amendment (2026-08-30, {task_id}): corpus management interface\n\n"
        "### 16.1 Body\n\ntext\n\n"
        "### 16.8 Proofs this amendment binds\n\n"
        f"{proofs}\n"
        "### 16.9 Endgame addendum\n\n```\ntests/api/test_not_frozen.py::test_in_an_unrelated_fence\n```\n\n"
        "## 17. Amendment (2026-08-29, TASK-0013): file product journey\n\n"
        "### 17.1 Body\n\n```\ntests/api/test_other_task.py::test_other\n```\n"
    )


def _make_tree(
    tmp_path: Path,
    *,
    risk_proofs: list[str | None],
    sidecar_proofs: list[str],
    frozen_lines: list[str] | None,
    with_sidecar: bool = True,
    task_id: str = "TASK-0016",
) -> Path:
    harness_dir = tmp_path / ".harness"
    _write_yaml(
        harness_dir / "tasks" / "SCHEMA.yaml",
        {
            "vocabularies": {
                "status": ["proposed", "gated", "verified", "complete"],
                "gate_status": ["pending", "pass", "fail", "skipped"],
            }
        },
    )
    _write_yaml(
        harness_dir / "tasks" / f"{task_id}.yaml",
        {"id": task_id, "phase": 2, "status": "proposed", "gates": {}},
    )
    _write_yaml(
        harness_dir / "tasks" / f"{task_id}.risk.yaml",
        {
            "task": task_id,
            "surfaces": [
                {
                    "id": "surface-a",
                    "evidence": [
                        {"claim": f"claim {i}", "disposition": "blocking" if p else "deferred", "proof": p}
                        for i, p in enumerate(risk_proofs)
                    ],
                }
            ],
        },
    )
    if with_sidecar:
        _write_yaml(
            harness_dir / "tasks" / f"{task_id}.subtasks.yaml",
            {
                "task": task_id,
                "subtasks": [
                    {"id": f"{task_id[5:]}.1", "status": "done", "proof": ["docs/specs/x.md §16 (appended)"]},
                    {"id": f"{task_id[5:]}.2", "status": "done", "proof": sidecar_proofs},
                ],
            },
        )
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": [{"id": 1, "status": "not-started"}]})
    _write_yaml(
        harness_dir / "learned" / "repo-model" / "index.yaml",
        {"discovery_categories": {c: {"present": False} for c in CANONICAL_CATEGORIES}},
    )
    (harness_dir / "attestation-paths.yaml").write_text("version: 1\npatterns: []\n", encoding="utf-8")
    contracts = tmp_path / "docs" / "specs" / "phase2-contracts.md"
    contracts.parent.mkdir(parents=True, exist_ok=True)
    contracts.write_text(_contracts_doc(frozen_lines, task_id=task_id), encoding="utf-8")
    return harness_dir


def _hits(tmp_path: Path, harness_dir: Path) -> list[check.Finding]:
    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=())
    return [f for f in findings if f.check_id == CHECK_ID]


def test_is_wired_into_run_all() -> None:
    """House pattern (test_check_attestation.py): the rule must be
    registered, not merely defined. The behavioural sibling of this
    structural assertion is every other test in this file, which reaches
    the rule ONLY through run_all."""
    assert "check_proof_ids_mismatch" in inspect.getsource(check.run_all)


def test_restatements_that_agree_produce_no_finding(tmp_path: Path) -> None:
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, PYTEST_B, E2E_A, None],
        sidecar_proofs=[PYTEST_A, PYTEST_B, VITEST_FILE],
        frozen_lines=[PYTEST_A, PYTEST_B, "", E2E_A, VITEST_FILE + "   (extended, not rewritten)"],
    )
    assert _hits(tmp_path, harness_dir) == []


def test_a_risk_title_absent_from_the_frozen_list_is_reported(tmp_path: Path) -> None:
    """The real TASK-0016 .1 dupe: a risk row cites a title §16.8 never
    froze. Blocking, record = the task, message names the drifted id."""
    rogue = "e2e/tests/journey.spec.ts::poisoned content is inert (second title for the same claim)"
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, E2E_A, rogue],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A, E2E_A],
    )
    hits = _hits(tmp_path, harness_dir)
    assert len(hits) == 1, hits
    finding = hits[0]
    assert finding.blocking is True
    assert finding.record == "TASK-0016"
    assert rogue in finding.message
    assert "risk-only" in finding.message
    assert PYTEST_A not in finding.message


def test_a_frozen_id_missing_from_risk_is_reported(tmp_path: Path) -> None:
    """The other direction of the symmetric difference: an id the
    contracts bound that no risk row claims (a renamed proof leaves this
    shape behind)."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A, PYTEST_B],
    )
    hits = _hits(tmp_path, harness_dir)
    assert len(hits) == 1, hits
    assert PYTEST_B in hits[0].message
    assert "frozen-only" in hits[0].message


def test_a_sidecar_id_that_was_never_frozen_is_reported(tmp_path: Path) -> None:
    """Sidecar leg is ⊆: a subtask claiming a test-level id outside the
    frozen list is the same class as the risk dupe."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[PYTEST_A, PYTEST_B],
        frozen_lines=[PYTEST_A],
    )
    hits = _hits(tmp_path, harness_dir)
    assert len(hits) == 1, hits
    assert PYTEST_B in hits[0].message
    assert "sidecar-unfrozen" in hits[0].message


def test_a_frozen_file_level_entry_binds_any_title_in_that_file(tmp_path: Path) -> None:
    """Contracts §16.8 freezes vitest proofs as FILES ("reported by the
    developer_loop gate rather than as pytest node ids"); risk cites one
    TITLE inside such a file. The file entry binds the title (no
    risk-only), and the file entry itself is not owed a risk row (no
    frozen-only). The title's trailing parenthetical must survive — only
    file-level lines carry a strippable annotation."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, VITEST_TITLE],
        sidecar_proofs=[PYTEST_A, VITEST_FILE],
        frozen_lines=[PYTEST_A, VITEST_FILE + "   (extended, not rewritten)"],
    )
    assert _hits(tmp_path, harness_dir) == []


def test_sidecar_file_level_entries_are_not_compared(tmp_path: Path) -> None:
    """A subtask listing a bare test FILE outside the frozen set (TASK-
    0016.4's api-client.test.ts) is a subtask proving more than was frozen,
    not a drifted restatement — only its test-level (`::`) ids are held to
    the frozen list."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[PYTEST_A, "frontend/src/lib/api-client.test.ts", "mypy src -> Success"],
        frozen_lines=[PYTEST_A],
    )
    assert _hits(tmp_path, harness_dir) == []


def test_a_prose_only_proofs_section_yields_nothing(tmp_path: Path) -> None:
    """§13.8 / §14.11 / §15.12 shape: no fenced ids → nothing to compare →
    silent, never a guess."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, PYTEST_B],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=None,
    )
    assert _hits(tmp_path, harness_dir) == []


def test_a_task_without_a_sidecar_is_not_examined(tmp_path: Path) -> None:
    """Scope from the unit spec: tasks carrying BOTH sidecars. A risk-only
    task with a drifted id is out of scope here (it is risk verify's
    territory today)."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, PYTEST_B],
        sidecar_proofs=[],
        frozen_lines=[PYTEST_A],
        with_sidecar=False,
    )
    assert _hits(tmp_path, harness_dir) == []


def test_fences_outside_the_proofs_subsection_are_ignored(tmp_path: Path) -> None:
    """The fixture doc carries fenced ids in §16.9 and in another task's
    §17.1 — neither is the frozen list. Only the task's own `Proofs this
    amendment binds` subsection binds, so those ids must not appear as
    frozen-only."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A],
    )
    assert _hits(tmp_path, harness_dir) == []


def test_a_corrupt_sidecar_does_not_abort_the_run(tmp_path: Path) -> None:
    """Fix 03 §6: load_ledger already reports the corrupt file as
    record.duplicate_key / record.unparseable; this rule must skip the
    task rather than raise and hide every other finding."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A],
    )
    (harness_dir / "tasks" / "TASK-0016.subtasks.yaml").write_text("task: TASK-0016\ntask: dup\n", encoding="utf-8")
    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=())
    assert [f for f in findings if f.check_id == CHECK_ID] == []
    assert any(f.check_id == "record.duplicate_key" for f in findings), findings


# --- review round 2: the contracts doc as a failure surface of its own -------------


def test_a_non_utf8_contracts_doc_is_reported_not_raised(tmp_path: Path) -> None:
    """Fix 03 §6: no single file may abort the run. The contracts doc is
    the only repo text this rule reads; one stray byte in it must become a
    blocking `proof_ids.contracts_unreadable` finding, not a
    UnicodeDecodeError out of run_all that hides every other finding."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A],
    )
    contracts = tmp_path / "docs" / "specs" / "phase2-contracts.md"
    contracts.write_bytes(contracts.read_bytes() + b"\n\xff\xfe bad bytes\n")
    try:
        findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=())
    except UnicodeDecodeError as exc:
        pytest.fail(f"run_all aborted on the contracts doc instead of reporting it: {exc}")
    hits = [f for f in findings if f.check_id == "proof_ids.contracts_unreadable"]
    assert len(hits) == 1, [f for f in findings if f.check_id.startswith("proof_ids.")]
    assert hits[0].blocking is True
    assert hits[0].record == "docs/specs/phase2-contracts.md"
    assert "TASK-0016" in hits[0].message
    assert [f for f in findings if f.check_id == CHECK_ID] == []


def test_a_missing_contracts_doc_with_a_scoped_task_is_reported(tmp_path: Path) -> None:
    """Deleting or renaming the contracts doc must not silently disable the
    rule: nothing else in check.py points at it (AUTHORITATIVE_DOC_POINTERS
    names only CLAUDE.md and IMPLEMENTATION_LOOP.md), so with a sidecar+risk
    task present and the doc absent the rule itself has to say so — even
    though the risk here carries a drifted id that could never be seen."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, PYTEST_B],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A],
    )
    (tmp_path / "docs" / "specs" / "phase2-contracts.md").unlink()
    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=())
    hits = [f for f in findings if f.check_id == "proof_ids.contracts_missing"]
    assert len(hits) == 1, [f for f in findings if f.check_id.startswith("proof_ids.")]
    assert hits[0].blocking is True
    assert hits[0].record == "docs/specs/phase2-contracts.md"
    assert "TASK-0016" in hits[0].message
    assert [f for f in findings if f.check_id == CHECK_ID] == []


def test_another_tasks_heading_that_mentions_the_task_is_not_its_amendment(tmp_path: Path) -> None:
    """A4: the amendment heading is the one whose parenthetical NAMES the
    task — `(date, TASK-NNNN):` — not any earlier heading that happens to
    mention it. Here §17 (TASK-0013) mentions TASK-0016 in its parenthetical,
    precedes §16 in the file, and its Proofs subsection is prose; picking it
    would make the rule silent for 0016's real drifted risk id."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, PYTEST_B],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A],
    )
    contracts = tmp_path / "docs" / "specs" / "phase2-contracts.md"
    decoy = (
        "## 17. Amendment (2026-08-29, TASK-0013, after TASK-0016): file product journey\n\n"
        "### 17.1 Body\n\ntext\n\n"
        "### 17.5 Proofs this amendment binds\n\nprose only here.\n\n"
    )
    text = contracts.read_text(encoding="utf-8")
    marker = "## 16. Amendment"
    contracts.write_text(text.replace(marker, decoy + marker, 1), encoding="utf-8")
    hits = _hits(tmp_path, harness_dir)
    assert len(hits) == 1, hits
    assert PYTEST_B in hits[0].message
    assert "risk-only" in hits[0].message


def test_a_pytest_id_followed_by_prose_in_the_sidecar_is_the_id_not_the_prose(tmp_path: Path) -> None:
    """A5: a sidecar evidence line `tests/x.py::test_a -> 3 passed` means
    test_a. A pytest node id never contains whitespace (Playwright titles
    do, so only `.py` paths are cut at the first space), so the trailing
    prose must not turn a frozen id into a sidecar-unfrozen false positive."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[f"{PYTEST_A} -> 3 passed"],
        frozen_lines=[PYTEST_A],
    )
    assert _hits(tmp_path, harness_dir) == []


def test_a_missing_contracts_doc_without_a_scoped_task_is_silent(tmp_path: Path) -> None:
    """The doc is consulted only on behalf of a sidecar+risk task. A ledger
    with no such task (a fixture tree in another test, or a repo before the
    first multi-writer task) owes the contracts doc nothing."""
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A],
        sidecar_proofs=[],
        frozen_lines=[PYTEST_A],
        with_sidecar=False,
    )
    (tmp_path / "docs" / "specs" / "phase2-contracts.md").unlink()
    findings = check.run_all(harness_dir, write=False, repo_root=tmp_path, doc_pointers=())
    assert [f for f in findings if f.check_id.startswith("proof_ids.")] == []


def test_a_frozen_title_ending_in_a_parenthetical_is_kept_whole(tmp_path: Path) -> None:
    """Pins the `"::" not in text` guard in _parse_proof_id directly: only
    FILE-level entries have a strippable trailing annotation. §16.8 froze a
    title ending in `(end to end)`; a risk row citing that title WITHOUT its
    parenthetical cites a test that does not exist, and must be reported on
    both sides. Stripping the frozen side would make the two agree."""
    truncated = VITEST_TITLE[: VITEST_TITLE.index(" (")]
    harness_dir = _make_tree(
        tmp_path,
        risk_proofs=[PYTEST_A, truncated],
        sidecar_proofs=[PYTEST_A],
        frozen_lines=[PYTEST_A, VITEST_TITLE],
    )
    hits = _hits(tmp_path, harness_dir)
    assert len(hits) == 1, hits
    assert f"risk-only=['{truncated}']" in hits[0].message
    assert f"frozen-only=['{VITEST_TITLE}']" in hits[0].message
