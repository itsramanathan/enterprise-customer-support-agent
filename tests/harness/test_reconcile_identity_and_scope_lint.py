"""R-F fold-ins (batch integration, 2026-09-05) — the cheap open items from the
S3 round-2/round-3 re-reviews:

1. Reviewer/agent independence compared case-SENSITIVELY, in two places
   (review.py's `_reviewer_independence_refusal` for verdict + attest
   modes; check.py's `_attested_analysis_at` for the first-impl-commit
   entailment): `agent: Impl-Agent` reviewed by `impl-agent` counted as
   independent. Now ONE shared helper (`_cli_ids.same_identity`: strip +
   casefold) decides for both tools.

2. A listed site whose `in_scope` is not a bool (missing, `0`, `""`, null,
   `"no"`) was dropped by `in_scope_paths` (so S4/S5 never saw it) while
   `lint_analysis` said nothing — an author could list a class site and
   neither touch it nor justify skipping it. Now `site_in_scope_not_bool`.

Every test builds its own throwaway repo under tmp_path.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from tools.harness import analysis, check, review
from tools.harness._store import write_yaml_atomic

TASK_ID = "TASK-0042"
FULL_SHA = "0123456789abcdef0123456789abcdef01234567"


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


def _analysis_doc(*, sites: list[dict[str, Any]] | None = None, attestation: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": TASK_ID,
        "tier": "full",
        "kind": "feature",
        "why": {"statement": "the root cause", "evidence": ["docs/x.md"], "reproduction": None},
        "class": "the class",
        "impact": {
            "sites": sites if sites is not None else [{"path": "src/x.py", "role": "primary", "in_scope": True}],
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0001"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "the strategy",
        "reviewer_attestation": attestation
        if attestation is not None
        else {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }


def _write_analysis(repo: Path, doc: dict[str, Any]) -> None:
    write_yaml_atomic(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml", doc)


def _write_task(repo: Path, task: dict[str, Any]) -> None:
    write_yaml_atomic(repo / ".harness" / "tasks" / f"{TASK_ID}.yaml", task)


# --- 1. identity: one casefolded compare for check.py and review.py --------------------


def test_check_treats_a_case_variant_reviewer_as_the_agent(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    attested = {"reviewer": "impl-agent", "head_sha": FULL_SHA, "agreed": True, "notes": None}
    _write_analysis(repo, _analysis_doc(attestation=attested))
    _commit_all(repo, "self-attested under a case variant")
    (repo / "src").mkdir()
    (repo / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
    impl = _commit_all(repo, "impl")
    task = {"id": TASK_ID, "status": "complete", "agent": "Impl-Agent", "predicted_files": ["src/x.py"], "commits": [impl]}

    findings = [
        f
        for f in check.check_analysis_attested_before_impl([task], repo / ".harness", repo_root=repo)
        if f.blocking and f.check_id == "analysis.unattested_before_impl"
    ]
    assert len(findings) == 1, [str(f) for f in findings]
    assert "self-attested" in findings[0].message, findings[0].message


def test_review_attest_mode_refuses_a_case_variant_of_the_agent(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_task(repo, {"id": TASK_ID, "agent": "impl-agent", "gates": {}})
    _write_analysis(repo, _analysis_doc())
    _commit_all(repo, "task + analysis")
    before = (repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml").read_text(encoding="utf-8")

    result = review.write_attestation(TASK_ID, "IMPL-AGENT", cwd=repo, tasks_dir=repo / ".harness" / "tasks")

    assert not result.ok, result.message
    assert "self-review" in result.message, result.message
    assert (repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml").read_text(encoding="utf-8") == before


def test_the_independence_helper_both_review_modes_share_casefolds() -> None:
    """`write_verdict` and `write_attestation` go through the same helper;
    proving it here covers verdict mode without staging a review range."""
    assert review._reviewer_independence_refusal("TASK-0001", "impl-agent", "IMPL-AGENT") is not None
    assert review._reviewer_independence_refusal("TASK-0001", " Impl-Agent ", "impl-agent") is not None
    assert review._reviewer_independence_refusal("TASK-0001", "impl-agent", "someone-else") is None


# --- 2. a listed site must say whether it is in scope ------------------------------------


def test_a_site_whose_in_scope_is_not_a_bool_is_a_lint_finding() -> None:
    for in_scope in ("no", 0, "", None, "true", 1):
        site: dict[str, Any] = {"path": "src/never.py", "role": "sibling", "in_scope": in_scope}
        doc = _analysis_doc(sites=[{"path": "src/x.py", "role": "primary", "in_scope": True}, site])
        codes = [f.code for f in analysis.lint_analysis(doc)]
        assert "site_in_scope_not_bool" in codes, (in_scope, codes)

    missing: dict[str, Any] = {"path": "src/never.py", "role": "sibling"}
    doc = _analysis_doc(sites=[missing])
    assert "site_in_scope_not_bool" in [f.code for f in analysis.lint_analysis(doc)]

    clean = _analysis_doc(
        sites=[
            {"path": "src/x.py", "role": "primary", "in_scope": True},
            {"path": "src/y.py", "role": "sibling", "in_scope": False, "reason": "phase 3"},
        ]
    )
    assert "site_in_scope_not_bool" not in [f.code for f in analysis.lint_analysis(clean)]
