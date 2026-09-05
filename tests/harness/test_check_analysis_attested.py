"""Fix 16 U3 + U8-schema (docs/harness-fixes/16-analysis-before-change.md
§2 rule 1, §7) — `check_analysis_attested_before_impl`: a task's FIRST
IMPLEMENTATION COMMIT (the first `commits:` entry touching any path
outside `.harness/tasks/TASK-NNNN.*`, batch-plan A3) must be preceded by
an ancestor commit at which `TASK-NNNN.analysis.yaml` exists, lints clean,
and carries `reviewer_attestation.agreed: true` from a reviewer who is
not the task's `agent`. Read AT the ancestor sha (`git show`), never from
the working tree. Plus the SCHEMA.yaml vocabulary this unit owns: task
`tier`, `analysis_disposition`, gate provenance `scope`.

Throwaway-git-repo fixture in tmp_path (same style as
test_check_commit_anchors.py); `.harness/` lives INSIDE the fixture repo
so the analysis file has a repo-relative path git can show. Never touches
the real ledger.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from tools.harness import analysis, check
from tools.harness._store import write_yaml_atomic

AGENT = "impl-agent"
REVIEWER = "independent-reviewer"
TASK_ID = "TASK-0042"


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


def _analysis_doc(*, attestation: dict | None = None) -> dict:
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
        or {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
        "created_at": "2026-09-04T00:00:00Z",
        "updated_at": "2026-09-04T00:00:00Z",
    }


# The writer's shape (batch integration R-A): a FULL object id, as
# `git rev-parse HEAD` records it — a short sha is what a hand edit looks like.
ATTESTED_AT = "0123456789abcdef0123456789abcdef01234567"


def _attested(*, reviewer: str = REVIEWER, agreed: bool = True) -> dict:
    return {"reviewer": reviewer, "head_sha": ATTESTED_AT, "agreed": agreed, "notes": None}


def _write_analysis(repo: Path, doc: dict) -> None:
    write_yaml_atomic(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml", doc)


def _write_src(repo: Path, content: str = "x = 1\n") -> None:
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "x.py").write_text(content, encoding="utf-8")


def _task(commits: list[str], **overrides) -> dict:
    task = {
        "id": TASK_ID,
        "status": "in-progress",
        "agent": AGENT,
        "predicted_files": ["src/x.py"],
        "commits": commits,
    }
    task.update(overrides)
    return task


def _run(repo: Path, task: dict) -> list[check.Finding]:
    return check.check_analysis_attested_before_impl([task], repo / ".harness", repo_root=repo)


def _blocking(findings: list[check.Finding]) -> list[check.Finding]:
    return [f for f in findings if f.blocking and f.check_id == "analysis.unattested_before_impl"]


# --- the rule ----------------------------------------------------------------


def test_analysis_committed_then_attested_then_impl_is_clean(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc())
    _commit_all(repo, "analysis")
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    _commit_all(repo, "attest")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    assert _blocking(_run(repo, _task([impl]))) == []


def test_attested_after_impl_is_a_finding(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc())
    _commit_all(repo, "analysis")
    _write_src(repo)
    impl = _commit_all(repo, "impl")
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    attest = _commit_all(repo, "attest — too late")

    findings = _blocking(_run(repo, _task([impl, attest])))
    assert len(findings) == 1
    assert findings[0].record == TASK_ID
    assert impl[:12] in findings[0].message
    assert "agreed" in findings[0].message


def test_working_tree_attestation_does_not_count_only_ancestor_content_does(tmp_path: Path) -> None:
    """The check reads the analysis AT the ancestor sha via git, never the
    working tree — an attestation present only on disk (uncommitted) or in
    a later commit must not satisfy the rule."""
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc())
    _commit_all(repo, "analysis")
    _write_src(repo)
    impl = _commit_all(repo, "impl")
    _write_analysis(repo, _analysis_doc(attestation=_attested()))  # uncommitted

    assert len(_blocking(_run(repo, _task([impl])))) == 1


def test_agreed_false_is_a_finding(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc(attestation=_attested(agreed=False)))
    _commit_all(repo, "analysis attested with disagree")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1
    assert "agreed" in findings[0].message


def test_reviewer_equal_to_agent_is_a_finding(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc(attestation=_attested(reviewer=f"  {AGENT} ")))
    _commit_all(repo, "self-attested")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1
    assert "self" in findings[0].message.lower()


def test_dirty_lint_at_ancestor_is_a_finding(tmp_path: Path) -> None:
    doc = _analysis_doc(attestation=_attested())
    doc["class"] = "PLACEHOLDER — the general pattern"
    repo = _init_repo(tmp_path)
    _write_analysis(repo, doc)
    _commit_all(repo, "attested but placeholder")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1
    assert "lint" in findings[0].message


def test_analysis_in_the_same_commit_as_impl_is_the_a3_case(tmp_path: Path) -> None:
    """Batch-plan A3: `.harness/tasks/TASK-NNNN.analysis.yaml` is not an
    attestation path, so a commit that adds the analysis alongside source
    IS the first implementation commit — and no ancestor of it carries the
    analysis. The message must say so, not just 'missing'."""
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    _write_src(repo)
    impl = _commit_all(repo, "analysis + impl together")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1
    msg = findings[0].message
    assert "first implementation commit" in msg
    assert "earlier commit" in msg
    assert impl[:12] in msg


def test_first_impl_commit_skips_own_record_only_commits(tmp_path: Path) -> None:
    """A commit touching only `.harness/tasks/TASK-NNNN.*` is not the first
    implementation commit (A3) — an earlier record-only entry in `commits:`
    must not shift the anchor; the analysis attested BEFORE the real impl
    commit still satisfies the rule."""
    repo = _init_repo(tmp_path)
    write_yaml_atomic(repo / ".harness" / "tasks" / f"{TASK_ID}.yaml", {"id": TASK_ID})
    record_only = _commit_all(repo, "record only")
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    _commit_all(repo, "attested analysis")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    assert _blocking(_run(repo, _task([record_only, impl]))) == []


def test_predates_disposition_is_silent_but_warns(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_src(repo)
    impl = _commit_all(repo, "impl, no analysis at all")
    task = _task([impl], analysis_disposition={"kind": "predates", "reason": "landed before fix16 U3"})

    findings = _run(repo, task)
    assert _blocking(findings) == []
    assert any(f.check_id == "analysis.predates" and not f.blocking for f in findings)


def test_exempt_and_cosmetic_tiers_and_no_commits_are_silent(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    assert _run(repo, _task([impl], tier="cosmetic")) == []
    assert _run(repo, _task([impl], tier="exempt")) == []
    assert _run(repo, _task([], status="proposed")) == []


def test_light_tier_is_still_checked(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    assert len(_blocking(_run(repo, _task([impl], tier="light")))) == 1


def test_unresolvable_commit_is_left_to_fix_04(tmp_path: Path) -> None:
    """fix 04's check_commit_anchors already reports an unresolvable entry;
    this rule stays silent rather than double-reporting."""
    repo = _init_repo(tmp_path)
    assert _run(repo, _task(["deadbeefdeadbeef"])) == []


# --- SCHEMA.yaml vocabulary (this unit owns SCHEMA.yaml) ---------------------

SCHEMA = {
    "vocabularies": {
        "status": ["proposed", "verified", "complete"],
        "gate_status": ["pending", "pass", "fail", "skipped"],
        "tier": ["exempt", "cosmetic", "light", "full"],
        "gate_scope": ["full", "localized"],
        "analysis_disposition_kind": ["predates"],
    }
}


def _ids(findings: list[check.Finding]) -> set[str]:
    return {f.check_id for f in findings}


def test_schema_flags_unknown_tier() -> None:
    task = {"id": "TASK-0001", "status": "proposed", "tier": "medium", "gates": {}}
    assert "schema.tier" in _ids(check.check_schema_conformance(SCHEMA, [task]))


def test_schema_accepts_every_tier_value_and_absence() -> None:
    for tier in ("exempt", "cosmetic", "light", "full"):
        task: dict[str, Any] = {"id": "TASK-0001", "status": "proposed", "tier": tier, "gates": {}}
        assert "schema.tier" not in _ids(check.check_schema_conformance(SCHEMA, [task]))
    task = {"id": "TASK-0001", "status": "proposed", "gates": {}}
    assert "schema.tier" not in _ids(check.check_schema_conformance(SCHEMA, [task]))


def test_schema_flags_unknown_gate_scope() -> None:
    task: dict[str, Any] = {
        "id": "TASK-0001",
        "status": "proposed",
        "gates": {"developer_loop": {"status": "pending", "scope": "partial"}},
    }
    findings = check.check_schema_conformance(SCHEMA, [task])
    assert any(f.check_id == "schema.gate_scope" and f.record == "TASK-0001.developer_loop" for f in findings)
    task["gates"]["developer_loop"]["scope"] = "localized"
    assert "schema.gate_scope" not in _ids(check.check_schema_conformance(SCHEMA, [task]))


def test_schema_flags_malformed_analysis_disposition() -> None:
    base = {"id": "TASK-0001", "status": "proposed", "gates": {}}
    for bad in (
        "predates",
        {"kind": "migrated", "reason": "x"},
        {"kind": "predates"},
        {"kind": "predates", "reason": "   "},
    ):
        task = dict(base, analysis_disposition=bad)
        assert "schema.analysis_disposition" in _ids(check.check_schema_conformance(SCHEMA, [task])), bad
    task = dict(base, analysis_disposition={"kind": "predates", "reason": "landed before fix16 U3"})
    assert "schema.analysis_disposition" not in _ids(check.check_schema_conformance(SCHEMA, [task]))


def test_schema_tier_vocab_missing_while_a_task_uses_tier_is_vacuous() -> None:
    schema = {"vocabularies": {"status": ["proposed"], "gate_status": ["pending"]}}
    task = {"id": "TASK-0001", "status": "proposed", "tier": "light", "gates": {}}
    findings = check.check_schema_conformance(schema, [task])
    assert any(f.check_id == "discovery.vacuous" and "tier" in f.message for f in findings)
    # ...but a schema without the vocab and a task without the field is fine.
    assert check.check_schema_conformance(schema, [{"id": "TASK-0001", "status": "proposed", "gates": {}}]) == []


# --- lint_analysis: attested content must be lintable --------------------------


def test_lint_analysis_lints_an_attested_document_under_the_one_rule_set() -> None:
    """An attested analysis (what the rule above must find at the ancestor
    sha) lints CLEAN when the block is the writer's shape — there is one
    rule set and no switch (batch integration R-A); the authored content
    is still judged, and a hand-typed block (short sha) is still dirty."""
    doc = _analysis_doc(attestation=_attested())
    assert analysis.lint_analysis(doc) == []
    doc["class"] = ""
    assert any(f.code == "empty_block" for f in analysis.lint_analysis(doc))
    hand_typed = _analysis_doc(attestation={**_attested(), "head_sha": "abc123"})
    assert any(f.code == "attestation.hand_written" for f in analysis.lint_analysis(hand_typed))


# --- review round 2: the anchor must never fail open on an empty per-commit diff ---


def _merge_only_repo(tmp_path: Path, *, attested: bool = False) -> tuple[Path, str]:
    """Reviewer's repro: analysis + src/x.py committed on a side branch, an
    unrelated commit on main, then `git merge --no-ff` — the task records
    ONLY the merge commit M. Plain `git diff-tree M` prints nothing."""
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "side")
    _write_analysis(repo, _analysis_doc(attestation=_attested() if attested else None))
    _write_src(repo)
    _commit_all(repo, "analysis + impl on side")
    _git(repo, "checkout", "-q", "master" if "master" in _git(repo, "branch", "--list", "master") else "main")
    (repo / "other.txt").write_text("other\n", encoding="utf-8")
    _commit_all(repo, "other")
    _git(repo, "merge", "-q", "--no-ff", "-m", "M", "side")
    return repo, _git(repo, "rev-parse", "HEAD")


def test_a_task_recording_only_its_merge_commit_is_still_judged(tmp_path: Path) -> None:
    """A merge commit's first-parent diff IS the task's change (the same
    side fix 04's `first^..last` reads). Recording only M must not bypass
    the rule: the analysis never existed on the mainline before M."""
    repo, merge = _merge_only_repo(tmp_path)
    task = _task([merge], status="complete")

    findings = _blocking(_run(repo, task))
    assert len(findings) == 1, [str(f) for f in _run(repo, task)]
    assert merge[:12] in findings[0].message
    # S4 on the same task already sees src/x.py via first^..last — the two
    # rules must agree on what the merge touched.
    assert check.check_analysis_sites_touched([task], repo / ".harness", repo_root=repo) == []


def test_a_root_commit_as_first_entry_is_still_judged(tmp_path: Path) -> None:
    """`git diff-tree <root>` prints nothing without --root; a task whose
    first entry is the repository's root commit has no ancestor at all,
    so the rule must fire rather than skip."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _write_analysis(repo, _analysis_doc())
    _write_src(repo)
    root = _commit_all(repo, "root: analysis + impl")

    findings = _blocking(_run(repo, _task([root])))
    assert len(findings) == 1
    assert root[:12] in findings[0].message


def test_an_unenumerable_commit_is_a_blocking_no_impl_anchor(tmp_path: Path, monkeypatch) -> None:
    """When git cannot enumerate a recorded commit's files at all, the rule
    cannot prove there was no implementation — it must fail closed, not
    `continue` (fix 04's house rule: an empty/absent diff is not evidence)."""
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    _commit_all(repo, "analysis")
    _write_src(repo)
    impl = _commit_all(repo, "impl")
    real = check._run_shell

    def failing_diff_tree(cmd: str, cwd: Path) -> tuple[int, str]:
        if " diff-tree " in cmd:
            return 128, ""
        return real(cmd, cwd)

    monkeypatch.setattr(check, "_run_shell", failing_diff_tree)

    findings = _run(repo, _task([impl]))
    anchors = [f for f in findings if f.check_id == "analysis.no_impl_anchor"]
    assert len(anchors) == 1 and anchors[0].blocking and anchors[0].record == TASK_ID


# --- review round 2: the analysis is judged AS IT STANDS at first^, not "any ancestor" ---


def test_analysis_rewritten_after_attestation_is_a_finding(tmp_path: Path) -> None:
    """Attest at A, rewrite the sites at B (attestation block kept as-is),
    implement at C: the reviewer agreed to A's content, not B's. Only the
    latest pre-implementation state (first^) can count."""
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    _commit_all(repo, "analysis attested")
    edited = _analysis_doc(attestation=_attested())
    edited["impact"]["sites"] = [{"path": "src/y.py", "role": "primary", "in_scope": True}]
    edited["strategy"] = "something the reviewer never saw"
    edited["reviewer_attestation"]["agreed"] = None  # the rewrite invalidates the attestation
    _write_analysis(repo, edited)
    _commit_all(repo, "analysis rewritten after attestation")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1, [str(f) for f in _run(repo, _task([impl]))]
    assert "agreed" in findings[0].message


def test_analysis_deleted_before_impl_is_a_finding(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_analysis(repo, _analysis_doc(attestation=_attested()))
    _commit_all(repo, "analysis attested")
    (repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml").unlink()
    _commit_all(repo, "analysis deleted")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1, [str(f) for f in _run(repo, _task([impl]))]
    assert "not present" in findings[0].message or "no ancestor" in findings[0].message


def test_schema_and_effective_tier_agree_on_null_blank_and_padded_tier() -> None:
    """Review round 2: `_effective_tier` strips and treats null/blank as
    absent (-> full) while schema conformance compared the raw value —
    `tier: null` (SCHEMA.yaml's bare template line) fired schema.tier for a
    task the rules read as full, and `tier: ' light '` fired while the
    rules read it as light. One normaliser, both readers."""
    for raw, effective in ((None, "full"), ("", "full"), ("   ", "full"), (" light ", "light")):
        task: dict[str, Any] = {"id": "TASK-0001", "status": "proposed", "tier": raw, "gates": {}}
        assert "schema.tier" not in _ids(check.check_schema_conformance(SCHEMA, [task])), raw
        assert check._effective_tier(task) == effective, raw


# --- review round 3: a malformed analysis at first^ is a finding, never a crash ---


def test_a_non_mapping_attestation_at_first_parent_is_a_finding_not_a_crash(tmp_path: Path) -> None:
    """`reviewer_attestation: yes` (the natural hand-written shape) raised
    AttributeError out of `_attested_analysis_at` via lint_analysis."""
    repo = _init_repo(tmp_path)
    for attestation in ("yes", [1], 7, True):
        doc = _analysis_doc()
        doc["reviewer_attestation"] = attestation
        _write_analysis(repo, doc)
        _commit_all(repo, f"analysis {attestation!r}")
        _write_src(repo, f"x = {attestation!r}\n")
        impl = _commit_all(repo, "impl")

        findings = _blocking(_run(repo, _task([impl])))
        assert len(findings) == 1, [str(f) for f in _run(repo, _task([impl]))]
        assert "field_not_mapping" in findings[0].message and "reviewer_attestation" in findings[0].message


def test_a_non_mapping_impact_at_first_parent_is_a_finding_not_a_crash(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    doc = _analysis_doc(attestation=_attested())
    doc["impact"] = 5
    _write_analysis(repo, doc)
    _commit_all(repo, "analysis")
    _write_src(repo)
    impl = _commit_all(repo, "impl")

    findings = _blocking(_run(repo, _task([impl])))
    assert len(findings) == 1, [str(f) for f in _run(repo, _task([impl]))]
    assert "field_not_mapping" in findings[0].message and "impact" in findings[0].message


def test_schema_flags_non_string_tier_values_and_effective_tier_reads_full() -> None:
    """Review round 2 NB-1: `_declared_tier` treated `tier: 3` / `[light]` /
    `true` / `{a: 1}` as absent, so schema.tier went quiet on values the
    spec says are flagged. They fire again; the rules read them as full
    (fail closed) without raising."""
    for raw in (3, ["light"], True, {"a": 1}):
        task: dict[str, Any] = {"id": "TASK-0001", "status": "proposed", "tier": raw, "gates": {}}
        assert "schema.tier" in _ids(check.check_schema_conformance(SCHEMA, [task])), raw
        assert check._effective_tier(task) == "full", raw
