"""Fix 16 U4 (docs/harness-fixes/16-analysis-before-change.md §2 rule 2,
§3) — `check_analysis_sites_touched`: at verified/complete, a task's
commits (fix 04's range enumeration, `_task_range_files`) must touch every
`impact.sites[].in_scope: true` path (`analysis.site_untouched`, one per
path), and a `tier: light` task whose diff touches >2 files, or anything
under docs/specs/ | migrations/ | ADR/ | `.harness/tasks/SCHEMA.yaml`, or
whose analysis is `kind: defect`, is `analysis.tier_understated`.
`analysis_disposition: predates` skips both.

Throwaway git repo in tmp_path with `.harness/` inside it; the analysis
file is read from the working tree (this is a completion-time check of
the CURRENT declaration against the recorded commits).
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from tools.harness import check
from tools.harness._store import load_yaml, write_yaml_atomic

TASK_ID = "TASK-0077"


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


def _commit_files(repo: Path, files: list[str], message: str = "impl") -> str:
    for rel in files:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{message}: {rel}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write_analysis(
    repo: Path, sites: list[dict[str, Any]], *, tier: str = "full", kind: str = "feature"
) -> None:
    doc = {
        "id": TASK_ID,
        "tier": tier,
        "kind": kind,
        "why": {"statement": "why", "evidence": [], "reproduction": "tests/x.py::test_y" if kind == "defect" else None},
        "class": "the class",
        "impact": {
            "sites": sites,
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0001"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "the strategy",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }
    write_yaml_atomic(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml", doc)


def _site(path: str, in_scope: bool = True) -> dict[str, Any]:
    site: dict[str, Any] = {"path": path, "role": "primary", "in_scope": in_scope}
    if not in_scope:
        site["reason"] = "out of scope for this test"
    return site


def _task(commits: list[str], **overrides: Any) -> dict[str, Any]:
    task: dict[str, Any] = {
        "id": TASK_ID,
        "status": "complete",
        "agent": "impl-agent",
        "predicted_files": [],
        "commits": commits,
    }
    task.update(overrides)
    return task


def _run(repo: Path, task: dict[str, Any]) -> list[check.Finding]:
    return check.check_analysis_sites_touched([task], repo / ".harness", repo_root=repo)


def _run_tier(repo: Path, task: dict[str, Any]) -> list[check.Finding]:
    """`analysis.tier_understated` has ONE emitter since batch integration
    R-B (it used to be this rule's too) — the tier tests below target it."""
    return check.check_analysis_tier_understated([task], repo / ".harness", repo_root=repo)


def _by_id(findings: list[check.Finding], check_id: str) -> list[check.Finding]:
    return [f for f in findings if f.check_id == check_id]


# --- site_untouched ------------------------------------------------------------


def test_every_in_scope_site_touched_is_clean(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"], "first")
    c2 = _commit_files(repo, ["src/b.py"], "second")
    _write_analysis(repo, [_site("src/a.py"), _site("src/b.py"), _site("src/never.py", in_scope=False)])

    assert _by_id(_run(repo, _task([c1, c2])), "analysis.site_untouched") == []


def test_in_scope_site_outside_the_task_diff_is_blocking_per_path(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    _write_analysis(repo, [_site("src/a.py"), _site("src/sibling.py"), _site("src/other.py")])

    findings = _by_id(_run(repo, _task([c1])), "analysis.site_untouched")
    assert len(findings) == 2
    assert all(f.blocking and f.record == TASK_ID for f in findings)
    assert sorted(f.message.split(" ", 1)[0] for f in findings) == ["src/other.py", "src/sibling.py"]


def test_out_of_scope_sites_are_ignored(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    _write_analysis(repo, [_site("src/a.py"), _site("src/sibling.py", in_scope=False)])

    assert _by_id(_run(repo, _task([c1])), "analysis.site_untouched") == []


def test_only_verified_or_complete_tasks_are_checked(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    _write_analysis(repo, [_site("src/missing.py")])

    for status in ("proposed", "in-progress", "gated", "abandoned"):
        assert _run(repo, _task([c1], status=status)) == []
    assert len(_by_id(_run(repo, _task([c1], status="verified")), "analysis.site_untouched")) == 1


def test_predates_disposition_skips_both_rules(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py", "src/b.py", "migrations/0001.py"])
    _write_analysis(repo, [_site("src/missing.py")], tier="light")
    task = _task([c1], tier="light", analysis_disposition={"kind": "predates", "reason": "landed before fix16 U3"})

    assert _run(repo, task) == []


def test_task_without_an_analysis_file_is_not_this_rules_business(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    assert _run(repo, _task([c1])) == []


def test_unresolvable_commits_are_left_to_fix_04(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _write_analysis(repo, [_site("src/missing.py")])
    assert _run(repo, _task(["deadbeefdeadbeef"])) == []


# --- tier_understated (light) --------------------------------------------------


def test_light_tier_within_two_files_and_no_heavy_paths_is_clean(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py", "tests/test_a.py"])
    _write_analysis(repo, [_site("src/a.py"), _site("tests/test_a.py")], tier="light")

    assert _by_id(_run_tier(repo, _task([c1], tier="light")), "analysis.tier_understated") == []


def test_light_tier_touching_three_files_is_understated(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py", "src/b.py", "src/c.py"])
    _write_analysis(repo, [_site("src/a.py"), _site("src/b.py"), _site("src/c.py")], tier="light")

    findings = _by_id(_run_tier(repo, _task([c1], tier="light")), "analysis.tier_understated")
    assert len(findings) == 1 and findings[0].blocking
    assert "3 files" in findings[0].message


def test_light_tier_touching_a_heavy_path_is_understated(tmp_path: Path) -> None:
    for heavy in ("migrations/versions/0099_x.py", "docs/specs/phase2-contracts.md", "ADR/0099-x.md", ".harness/tasks/SCHEMA.yaml"):
        base = tmp_path / heavy.replace("/", "_").replace(".", "_")
        base.mkdir()
        repo = _init_repo(base)
        c1 = _commit_files(repo, [heavy])
        _write_analysis(repo, [_site(heavy)], tier="light")

        findings = _by_id(_run_tier(repo, _task([c1], tier="light")), "analysis.tier_understated")
        assert len(findings) == 1, heavy
        assert heavy in findings[0].message


def test_light_tier_with_defect_kind_is_understated(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    _write_analysis(repo, [_site("src/a.py")], tier="light", kind="defect")

    findings = _by_id(_run_tier(repo, _task([c1], tier="light")), "analysis.tier_understated")
    assert len(findings) == 1
    assert "defect" in findings[0].message


def test_full_tier_is_never_understated_by_this_rule(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py", "src/b.py", "src/c.py", "migrations/versions/0099_x.py"])
    _write_analysis(repo, [_site("src/a.py"), _site("src/b.py"), _site("src/c.py"), _site("migrations/versions/0099_x.py")])

    assert _by_id(_run_tier(repo, _task([c1])), "analysis.tier_understated") == []
    assert _by_id(_run_tier(repo, _task([c1], tier="full")), "analysis.tier_understated") == []


def test_tier_falls_back_to_the_analysis_declaration_when_the_task_record_has_none(tmp_path: Path) -> None:
    """The task record's top-level `tier` is the vocabulary owner (SCHEMA.
    yaml); an analysis file written by `analysis.py new --tier light` also
    declares one. A record with no `tier` but a `light` analysis is still
    judged as light — the declaration the author actually made."""
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py", "src/b.py", "src/c.py"])
    _write_analysis(repo, [_site("src/a.py"), _site("src/b.py"), _site("src/c.py")], tier="light")

    assert len(_by_id(_run_tier(repo, _task([c1])), "analysis.tier_understated")) == 1


# --- review round 3: a malformed analysis is a finding on ITS task, never a crash --

OTHER_ID = "TASK-0078"


def _write_raw_analysis(repo: Path, task_id: str, doc: Any) -> None:
    write_yaml_atomic(repo / ".harness" / "tasks" / f"{task_id}.analysis.yaml", doc)


def test_a_non_mapping_impact_is_blocking_and_does_not_hide_another_task(tmp_path: Path) -> None:
    """`impact: x` used to raise AttributeError out of in_scope_paths and
    abort the whole check. It must be blocking `analysis.malformed` on THIS
    task, and the next task's `site_untouched` must still be reported."""
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    _write_analysis(repo, [_site("src/a.py")])
    doc = load_yaml(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml")
    doc["impact"] = "x"
    _write_raw_analysis(repo, TASK_ID, doc)
    other = load_yaml(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml")
    other["id"] = OTHER_ID
    other["impact"] = {"sites": [_site("src/a.py"), _site("src/never.py")], "adrs": ["ADR-0001"]}
    _write_raw_analysis(repo, OTHER_ID, other)

    tasks = [_task([c1]), _task([c1], id=OTHER_ID)]
    findings = check.check_analysis_sites_touched(tasks, repo / ".harness", repo_root=repo)
    # S5 is the one reporter of the shape defect (same harness dir, same doc);
    # S4 must survive the malformed file and still judge the next task.
    malformed = _by_id(check.check_predicted_files_drift(tasks, repo / ".harness"), "analysis.malformed")
    assert [f.record for f in malformed] == [TASK_ID], [str(f) for f in malformed]
    assert malformed[0].blocking and "impact" in malformed[0].message
    assert _by_id(findings, "analysis.malformed") == []
    untouched = _by_id(findings, "analysis.site_untouched")
    assert [(f.record, f.message.split(" ", 1)[0]) for f in untouched] == [(OTHER_ID, "src/never.py")]


def test_a_non_mapping_document_and_scalar_sites_do_not_crash_s4(tmp_path: Path) -> None:
    """S4 reads the coerced document (no sites -> nothing untouched) and
    leaves the shape report to S5."""
    repo = _init_repo(tmp_path)
    c1 = _commit_files(repo, ["src/a.py"])
    _write_raw_analysis(repo, TASK_ID, ["a"])
    assert _run(repo, _task([c1])) == []
    assert "document_not_mapping" in _by_id(
        check.check_predicted_files_drift([_task([c1])], repo / ".harness"), "analysis.malformed"
    )[0].message

    _write_analysis(repo, [_site("src/a.py")])
    doc = load_yaml(repo / ".harness" / "tasks" / f"{TASK_ID}.analysis.yaml")
    doc["impact"]["sites"] = "src/a.py"
    _write_raw_analysis(repo, TASK_ID, doc)
    assert _run(repo, _task([c1])) == []
    assert "impact.sites" in _by_id(
        check.check_predicted_files_drift([_task([c1])], repo / ".harness"), "analysis.malformed"
    )[0].message


def test_a_unicode_site_path_actually_touched_is_clean(tmp_path: Path) -> None:
    """Reviewer NB-2: `git diff --name-only` quotes non-ASCII paths
    (`"src/\\303\\274n..."`) unless core.quotepath is off, so a touched
    site was reported untouched."""
    repo = _init_repo(tmp_path)
    path = "src/ünïcode.py"
    c1 = _commit_files(repo, [path])
    _write_analysis(repo, [_site(path)])

    assert _by_id(_run(repo, _task([c1])), "analysis.site_untouched") == [], [str(f) for f in _run(repo, _task([c1]))]
