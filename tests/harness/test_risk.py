"""risk.py must lint a proposal-time risk YAML for internal consistency and
verify at gate time that every claimed proof actually exists, collects a
real test, and passes at HEAD — never counting accepted-risk/deferred
claims as proof, and never accepting a proof that was written or modified
after the fact.
"""
from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tools.harness import risk


def _base_surface(**overrides):
    surface = {
        "id": "publish-agent",
        "route": "POST /api/v1/agents/{id}/publish",
        "actors": {
            "matrix": [
                {"role": "admin", "allowed": True, "expect": 200},
                {"role": "editor", "allowed": False, "expect": 403},
                {"role": "non-member", "allowed": False, "expect": 404},
            ],
            "equivalent_verbs": [],
        },
        "state": {
            "persists": ["agents.published_version_id"],
            "before": "draft exists, unpublished",
            "after": "draft becomes the active published version",
            "illegal_transitions": [
                "archived agent -> published (archived agents cannot be republished)",
            ],
        },
        "atomicity": {
            "mechanism": "row lock",
            "midway_failure": "transaction rolls back, no partial publish",
        },
        "concurrency": {
            "contended": ["agents.status"],
            "interleavings": ["publish || archive"],
            "accepted_race": None,
        },
        "trust": {
            "inputs": [
                {"field": "draft_version_id", "required": True,
                 "supplied_by": "UI", "on_missing": "422"},
            ],
            "below_ui_reachable": False,
        },
        "evidence": [
            {"claim": "admin can publish, editor and non-member are denied (role matrix)",
             "proof": "tests/api/test_publish.py::test_role_matrix",
             "kind": "api", "disposition": "blocking", "required_by": "production",
             "verified_sha": None},
            {"claim": "archived agent -> published is rejected as an illegal transition",
             "proof": "tests/api/test_publish.py::test_illegal_transition",
             "kind": "api", "disposition": "blocking", "required_by": "production",
             "verified_sha": None},
            {"claim": "missing draft_version_id on publish fails closed with 422",
             "proof": "tests/api/test_publish.py::test_missing_draft_version_id",
             "kind": "api", "disposition": "blocking", "required_by": "production",
             "verified_sha": None},
            {"claim": "concurrent publish || archive does not corrupt agents.status",
             "proof": "tests/api/test_publish.py::test_publish_archive_race",
             "kind": "interleaving", "disposition": "blocking", "required_by": "production",
             "verified_sha": None},
        ],
    }
    surface.update(overrides)
    return surface


def _base_risk(**overrides):
    doc = {
        "task": "TASK-9999",
        "surfaces": [_base_surface()],
        "production_impacting": True,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    doc.update(overrides)
    return doc


# --------------------------------------------------------------------------
# lint: clean pass
# --------------------------------------------------------------------------

def test_lint_clean_risk_yaml_has_no_errors():
    errors = risk.lint_risk(_base_risk())
    assert errors == []


def test_lint_empty_actors_matrix_is_an_error():
    """A surface with actors: {matrix: []} passes the section-presence check
    (the key exists, isn't None) but declares nothing to verify — that must
    not read as a clean lint. This is the same failure shape as U5's
    string-annotation bug: an empty discovery silently producing zero
    violations looks identical to a genuinely clean surface."""
    doc = _base_risk()
    doc["surfaces"][0]["actors"]["matrix"] = []
    errors = risk.lint_risk(doc)
    assert any("actors.matrix is empty" in e for e in errors)


def test_lint_empty_evidence_list_is_an_error():
    doc = _base_risk()
    doc["surfaces"][0]["evidence"] = []
    errors = risk.lint_risk(doc)
    assert any("evidence list is empty" in e for e in errors)


def test_lint_missing_section_is_an_error():
    doc = _base_risk()
    del doc["surfaces"][0]["atomicity"]
    errors = risk.lint_risk(doc)
    assert any("missing required section 'atomicity'" in e for e in errors)


def test_lint_actors_row_without_matching_evidence_is_an_error():
    doc = _base_risk()
    doc["surfaces"][0]["actors"]["matrix"].append(
        {"role": "viewer", "allowed": False, "expect": 403}
    )
    errors = risk.lint_risk(doc)
    assert any("viewer" in e and "no matching evidence" in e for e in errors)


def test_lint_illegal_transition_without_evidence_is_an_error():
    doc = _base_risk()
    doc["surfaces"][0]["state"]["illegal_transitions"].append(
        "deleted agent -> published (deleted agents cannot resurface)"
    )
    errors = risk.lint_risk(doc)
    assert any("deleted agent" in e for e in errors)


def test_lint_required_trust_input_without_evidence_is_an_error():
    doc = _base_risk()
    doc["surfaces"][0]["trust"]["inputs"].append(
        {"field": "target_model_id", "required": True, "supplied_by": "UI", "on_missing": "422"}
    )
    errors = risk.lint_risk(doc)
    assert any("target_model_id" in e for e in errors)


def test_lint_contended_pair_without_evidence_is_an_error():
    doc = _base_risk()
    doc["surfaces"][0]["concurrency"]["interleavings"].append("publish || delete")
    errors = risk.lint_risk(doc)
    assert any("publish || delete" in e for e in errors)


# --------------------------------------------------------------------------
# lint: the four named hard errors
# --------------------------------------------------------------------------

def test_lint_atomicity_none_with_contended_resource_is_a_hard_error():
    doc = _base_risk()
    doc["surfaces"][0]["atomicity"]["mechanism"] = "none"
    errors = risk.lint_risk(doc)
    assert any("atomicity.mechanism is 'none'" in e for e in errors)


def test_lint_atomicity_none_with_no_contended_resource_is_fine():
    doc = _base_risk()
    doc["surfaces"][0]["atomicity"]["mechanism"] = "none"
    doc["surfaces"][0]["concurrency"]["contended"] = []
    doc["surfaces"][0]["concurrency"]["interleavings"] = []
    errors = risk.lint_risk(doc)
    assert not any("atomicity.mechanism is 'none'" in e for e in errors)


def test_lint_below_ui_reachable_requires_api_kind_evidence():
    doc = _base_risk()
    doc["surfaces"][0]["trust"]["below_ui_reachable"] = True
    for row in doc["surfaces"][0]["evidence"]:
        row["kind"] = "browser"
    errors = risk.lint_risk(doc)
    assert any("below_ui_reachable is true but no evidence row has kind: api" in e for e in errors)


def test_lint_below_ui_reachable_with_api_evidence_is_fine():
    doc = _base_risk()
    doc["surfaces"][0]["trust"]["below_ui_reachable"] = True
    # base surface's evidence rows already carry kind: api
    errors = risk.lint_risk(doc)
    assert not any("below_ui_reachable" in e for e in errors)


def test_lint_equivalent_verb_at_lower_tier_is_a_hard_error():
    doc = _base_risk()
    archive_surface = _base_surface(
        id="archive-agent",
        route="POST /api/v1/agents/{id}/archive",
    )
    archive_surface["actors"]["matrix"] = [
        {"role": "editor", "allowed": True, "expect": 200},
        {"role": "non-member", "allowed": False, "expect": 404},
    ]
    doc["surfaces"][0]["actors"]["equivalent_verbs"] = [
        {"verb": "agent.archive", "when": "archiving a published agent is effectively unpublish"},
    ]
    doc["surfaces"].append(archive_surface)
    errors = risk.lint_risk(doc)
    assert any(
        "equivalent_verbs entry 'agent.archive'" in e and "lower tier" in e for e in errors
    )


def test_lint_equivalent_verb_at_same_or_higher_tier_is_fine():
    doc = _base_risk()
    archive_surface = _base_surface(
        id="archive-agent",
        route="POST /api/v1/agents/{id}/archive",
    )
    # archive requires admin, same tier as publish -> no violation
    doc["surfaces"][0]["actors"]["equivalent_verbs"] = [
        {"verb": "agent.archive", "when": "archiving a published agent is effectively unpublish"},
    ]
    doc["surfaces"].append(archive_surface)
    errors = risk.lint_risk(doc)
    assert not any("lower tier" in e for e in errors)


def test_lint_accepted_risk_without_owner_date_reason_is_an_error():
    doc = _base_risk()
    doc["surfaces"][0]["evidence"][0]["disposition"] = "accepted-risk"
    doc["surfaces"][0]["evidence"][0]["accepted_risk"] = {"owner": None, "date": None, "reason": None}
    errors = risk.lint_risk(doc)
    assert any("accepted-risk missing" in e for e in errors)


def test_lint_accepted_risk_with_full_block_is_fine():
    doc = _base_risk()
    doc["surfaces"][0]["evidence"][0]["disposition"] = "accepted-risk"
    doc["surfaces"][0]["evidence"][0]["accepted_risk"] = {
        "owner": "itsramanathan", "date": "2026-08-25", "reason": "prototype only",
    }
    errors = risk.lint_risk(doc)
    assert not any("accepted-risk missing" in e for e in errors)


# --------------------------------------------------------------------------
# verify: proofs and dispositions
# --------------------------------------------------------------------------


def _write_passing_test(dir_: Path, name: str = "test_x.py") -> str:
    path = dir_ / name
    path.write_text(
        "def test_it():\n"
        "    assert True\n"
    )
    return f"{name}::test_it"


def _write_failing_test(dir_: Path, name: str = "test_x.py") -> str:
    path = dir_ / name
    path.write_text(
        "def test_it():\n"
        "    assert False\n"
    )
    return f"{name}::test_it"


def _minimal_risk_with_proof(proof: str, disposition: str = "blocking", **claim_overrides):
    doc = _base_risk()
    doc["surfaces"][0]["evidence"] = [
        {
            "claim": "the one claim under test",
            "proof": proof,
            "kind": "api",
            "disposition": disposition,
            "required_by": "production",
            "verified_sha": None,
            **claim_overrides,
        }
    ]
    return doc


def test_verify_zero_surfaces_is_a_hard_error_not_a_vacuous_pass(tmp_path):
    """`for surface in risk.get("surfaces") or []` over an empty/absent
    surfaces list would otherwise leave result.ok=True with zero errors —
    indistinguishable from a genuinely clean verify. Per the "found 0,
    therefore 0 problems must be a hard error" principle, this must fail."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    doc = _base_risk(surfaces=[])
    result = risk.verify_risk(doc, repo_root=tmp_path)
    assert result.ok is False
    assert any("no surfaces" in e for e in result.errors)


def test_verify_surface_with_no_evidence_is_a_hard_error(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    doc = _base_risk()
    doc["surfaces"][0]["evidence"] = []
    result = risk.verify_risk(doc, repo_root=tmp_path)
    assert result.ok is False
    assert any("no evidence rows" in e for e in result.errors)


def test_verify_blocking_claim_with_passing_proof_passes_and_stamps_sha(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    proof = _write_passing_test(tmp_path)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add test"], cwd=tmp_path, check=True)

    doc = _minimal_risk_with_proof(proof)
    result = risk.verify_risk(doc, repo_root=tmp_path)

    assert result.ok is True
    assert result.errors == []
    assert result.claims[0].passed is True
    assert result.updated_risk["surfaces"][0]["evidence"][0]["verified_sha"] is not None


def test_verify_blocking_claim_with_no_proof_is_a_hard_error():
    doc = _minimal_risk_with_proof(None)
    doc["surfaces"][0]["evidence"][0]["proof"] = None
    result = risk.verify_risk(doc, repo_root=REPO_ROOT)
    assert result.ok is False
    assert any("has no proof" in e for e in result.errors)


def test_verify_blocking_claim_with_failing_proof_is_a_hard_error(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    proof = _write_failing_test(tmp_path)
    doc = _minimal_risk_with_proof(proof)
    result = risk.verify_risk(doc, repo_root=tmp_path)
    assert result.ok is False
    assert any("did not pass" in e for e in result.errors)


def test_verify_blocking_claim_with_missing_proof_file_is_a_hard_error(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    doc = _minimal_risk_with_proof("tests/does_not_exist.py::test_missing")
    result = risk.verify_risk(doc, repo_root=tmp_path)
    assert result.ok is False
    assert any("does not exist" in e for e in result.errors)


def test_verify_accepted_risk_never_counts_as_proof(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    doc = _minimal_risk_with_proof(
        None, disposition="accepted-risk",
        accepted_risk={"owner": "x", "date": "2026-08-25", "reason": "deferred to next phase"},
    )
    result = risk.verify_risk(doc, repo_root=tmp_path)
    assert result.ok is True  # accepted-risk with no proof is not itself a failure
    assert len(result.accepted_risk_register) == 1
    assert result.claims[0].passed is False  # never counted as proven
    assert result.claims[0].disposition == "accepted-risk"


def test_verify_deferred_never_counts_as_proof(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    doc = _minimal_risk_with_proof(None, disposition="deferred")
    result = risk.verify_risk(doc, repo_root=tmp_path)
    assert result.ok is True
    assert len(result.accepted_risk_register) == 1
    assert result.claims[0].passed is False


# --------------------------------------------------------------------------
# verify: ancestry and modification, against a scripted throwaway git repo
# --------------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(cwd: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=cwd, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=cwd, check=True)


def test_verify_flags_proof_committed_after_implementation_started(tmp_path):
    """RED-before-GREEN means the test lands at or before the first
    implementation commit. A proof introduced only after the task's first
    commit is a signal the implementer wrote code, then wrote a matching
    test — flagged as a warning, not a hard failure."""
    _init_repo(tmp_path)

    (tmp_path / "impl.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first task commit: implementation"], cwd=tmp_path, check=True)
    first_commit = _git(tmp_path, "rev-parse", "HEAD")

    proof = _write_passing_test(tmp_path)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "second task commit: test added late"], cwd=tmp_path, check=True)
    second_commit = _git(tmp_path, "rev-parse", "HEAD")

    doc = _minimal_risk_with_proof(proof)
    task = {"commits": [first_commit, second_commit]}
    result = risk.verify_risk(doc, repo_root=tmp_path, task=task)

    assert result.ok is True  # flagged, not a hard failure
    assert any("first committed" in w and "not an ancestor" in w for w in result.warnings)


def test_verify_does_not_flag_proof_committed_first(tmp_path):
    _init_repo(tmp_path)

    proof = _write_passing_test(tmp_path)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "RED: add failing test"], cwd=tmp_path, check=True)
    first_commit = _git(tmp_path, "rev-parse", "HEAD")

    (tmp_path / "impl.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "GREEN: implement"], cwd=tmp_path, check=True)
    second_commit = _git(tmp_path, "rev-parse", "HEAD")

    doc = _minimal_risk_with_proof(proof)
    task = {"commits": [first_commit, second_commit]}
    result = risk.verify_risk(doc, repo_root=tmp_path, task=task)

    assert result.ok is True
    assert result.warnings == []


def test_verify_flags_proof_modified_more_than_once_within_task_as_hard_error(tmp_path):
    """A migration-immutability-style defect: the proof itself is a mutation
    surface. If it's edited again within the same task after its introducing
    commit, that's a hard error — the proof could have been weakened to make
    a broken implementation pass."""
    _init_repo(tmp_path)

    proof = _write_passing_test(tmp_path)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "RED: add failing test"], cwd=tmp_path, check=True)
    first_commit = _git(tmp_path, "rev-parse", "HEAD")

    # proof file touched again in a later commit within the same task
    (tmp_path / "test_x.py").write_text(
        "def test_it():\n    assert True  # touched again\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "quietly weaken the test"], cwd=tmp_path, check=True)
    second_commit = _git(tmp_path, "rev-parse", "HEAD")

    doc = _minimal_risk_with_proof(proof)
    task = {"commits": [first_commit, second_commit]}
    result = risk.verify_risk(doc, repo_root=tmp_path, task=task)

    assert result.ok is False
    assert any("modified" in e and "mutation surface" in e for e in result.errors)


def test_verify_does_not_flag_proof_touched_exactly_once(tmp_path):
    _init_repo(tmp_path)
    proof = _write_passing_test(tmp_path)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "RED: add failing test"], cwd=tmp_path, check=True)
    first_commit = _git(tmp_path, "rev-parse", "HEAD")

    (tmp_path / "impl.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "GREEN"], cwd=tmp_path, check=True)
    second_commit = _git(tmp_path, "rev-parse", "HEAD")

    doc = _minimal_risk_with_proof(proof)
    task = {"commits": [first_commit, second_commit]}
    result = risk.verify_risk(doc, repo_root=tmp_path, task=task)

    assert result.ok is True
    assert not any("mutation surface" in e for e in result.errors)


# --------------------------------------------------------------------------
# TASK-0003.risk.yaml: the worked example must itself lint cleanly, and its
# not-yet-implemented blocking claim (proof: null) must fail verify — the
# tool refusing an honest not-yet-implemented state.
# --------------------------------------------------------------------------


def test_task_0003_risk_yaml_lints_clean():
    path = REPO_ROOT / ".harness" / "tasks" / "TASK-0003.risk.yaml"
    with path.open("r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    errors = risk.lint_risk(doc)
    assert errors == [], errors


def test_task_0003_risk_yaml_verify_fails_on_unproven_blocking_claim():
    path = REPO_ROOT / ".harness" / "tasks" / "TASK-0003.risk.yaml"
    with path.open("r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    result = risk.verify_risk(doc, repo_root=REPO_ROOT)
    assert result.ok is False
    assert any("no proof" in e for e in result.errors)
