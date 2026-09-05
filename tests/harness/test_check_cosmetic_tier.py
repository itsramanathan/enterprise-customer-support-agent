"""S9 (fix 16 U9 wiring, batch 2026-09-04): `tier: cosmetic` is VERIFIED against the
task's diff, not merely declared.

fix 16 §3: cosmetic = "no behaviour change", checked mechanically — P-U9's
`tools/harness/_cosmetic.classify_diff` (AST / token-stream / path rules). A
cosmetic task carries no analysis file and (U10) runs localized gates, so a
`tier: cosmetic` that nothing verifies is a free pass around fix 16. The
class: a tier's promise asserted by the task record, never derived from the
diff — the class R-B closed for `light` (size/path bounds) and `defect`
(never below full). The verdict is a REASON inside the ONE emitter
(`check_analysis_tier_understated`, R-B), never a second emitter.

Rules under test:
- every path fix 04's range (`commits[0]^..commits[-1]`) touches must be
  cosmetic per `classify_diff`, EXCEPT ledger writes that fix 04 already
  calls attestation-only (`LEDGER_TASK_RECORD_RE` floor + the attestation
  allowlist) — a task's own gate stamp is not behaviour;
- any non-cosmetic verdict -> blocking `analysis.tier_understated <TASK>`
  naming the path and the first difference;
- at ANY status with resolvable commits (a non-cosmetic verdict never becomes
  cosmetic later);
- an unenumerable range fails CLOSED (a reason, not silence);
- `analysis_disposition: predates` still skips; other tiers are untouched.

Every test builds its own throwaway repo + ledger under tmp_path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from tests.harness.test_reconcile_tier_understated import TASK_ID, _commit_all, _git, _ledger, _write
from tools.harness import check
from tools.harness._cosmetic import classify_diff

COMMENT_ONLY_BEFORE = "# before\nVALUE = 1\n"
COMMENT_ONLY_AFTER = "# after (a typo fixed)\nVALUE = 1\n"
LITERAL_CHANGED = "# after\nVALUE = 2\n"


def _seeded_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, "README.md", "seed\n")
    _write(repo, "src/pkg/mod.py", COMMENT_ONLY_BEFORE)
    _commit_all(repo, "seed")
    return repo


def _cosmetic_task(harness_dir: Path, commits: list[str], *, status: str = "complete", **extra: Any) -> None:
    """Rewrite the fixture task record as a cosmetic task WITHOUT an analysis
    file (fix 16 §3: cosmetic owes none) — `_ledger` wrote one."""
    (harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml").unlink(missing_ok=True)
    task: dict[str, Any] = {
        "id": TASK_ID,
        "phase": 2,
        "status": status,
        "agent": "impl-agent",
        "tier": "cosmetic",
        "predicted_files": [],
        "commits": commits,
        "gates": {},
    }
    task.update(extra)
    (harness_dir / "tasks" / f"{TASK_ID}.yaml").write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")


def _task_record(harness_dir: Path) -> dict[str, Any]:
    return dict(yaml.safe_load((harness_dir / "tasks" / f"{TASK_ID}.yaml").read_text(encoding="utf-8")))


def _understated(harness_dir: Path, repo: Path) -> list[check.Finding]:
    return check.check_analysis_tier_understated([_task_record(harness_dir)], harness_dir, repo_root=repo)


def _run_all_understated(harness_dir: Path, repo: Path) -> list[check.Finding]:
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    return [f for f in findings if f.check_id == "analysis.tier_understated"]


def _cosmetic_fixture(tmp_path: Path, after: str) -> tuple[Path, Path, str]:
    """seed -> one commit changing src/pkg/mod.py to `after` alongside the
    task's own record (the ride-along every task commit carries). Returns
    (repo, harness_dir, sha)."""
    repo = _seeded_repo(tmp_path)
    harness_dir = _ledger(repo, [], [], kind="feature", task_tier="cosmetic", analysis_tier=None)
    _cosmetic_task(harness_dir, [])
    _commit_all(repo, "seed ledger")
    _write(repo, "src/pkg/mod.py", after)
    # the gate stamp rides along in the task's own commit (LEDGER_TASK_RECORD_RE floor)
    _cosmetic_task(harness_dir, [], gates={"lint": {"status": "pending"}})
    sha = _commit_all(repo, f"harness({TASK_ID}): cosmetic")
    _cosmetic_task(harness_dir, [sha])
    return repo, harness_dir, sha


# --- the verdict is a reason on the one emitter -------------------------------------------


def test_a_comment_only_change_is_cosmetic(tmp_path: Path) -> None:
    """The commit touches src/pkg/mod.py (comment edit), .harness/tasks/TASK-0042.yaml
    (the LEDGER_TASK_RECORD_RE floor) and the fixture's other ledger files
    already in the seed — nothing behavioural: clean."""
    repo, harness_dir, _ = _cosmetic_fixture(tmp_path, COMMENT_ONLY_AFTER)
    assert _understated(harness_dir, repo) == []


def _verdict_for(repo: Path, sha: str, path: str) -> Any:
    """The classifier's own verdict for `path` over the task range — the
    expected message text is derived from the public API, never retyped."""
    (verdict,) = [v for v in classify_diff(repo, f"{sha}^", sha) if v.path == path]
    return verdict


def test_a_literal_change_declared_cosmetic_is_tier_understated(tmp_path: Path) -> None:
    repo, harness_dir, sha = _cosmetic_fixture(tmp_path, LITERAL_CHANGED)
    findings = _understated(harness_dir, repo)
    assert [(f.check_id, f.blocking, f.record) for f in findings] == [("analysis.tier_understated", True, TASK_ID)]
    message = findings[0].message
    assert "cosmetic" in message and "src/pkg/mod.py" in message, message
    verdict = _verdict_for(repo, sha, "src/pkg/mod.py")
    assert not verdict.ok and verdict.first_difference, verdict
    assert verdict.first_difference in message, (verdict, message)


def test_a_ride_along_ledger_write_on_an_attestation_path_is_not_behaviour(tmp_path: Path) -> None:
    """`.harness/checkpoints.md` is not a doc path `classify` accepts (it
    fails closed on `.harness/**`), but fix 04 already calls it attestation-
    only via the allowlist — the same set is exempt here, so a cosmetic task
    can record its checkpoint line."""
    repo = _seeded_repo(tmp_path)
    harness_dir = _ledger(repo, [], [], kind="feature", task_tier="cosmetic", analysis_tier=None)
    (harness_dir / "attestation-paths.yaml").write_text(
        "version: 1\npatterns:\n- '^\\.harness/checkpoints\\.md$'\n", encoding="utf-8"
    )
    _cosmetic_task(harness_dir, [])
    _write(repo, ".harness/checkpoints.md", "seed\n")
    _commit_all(repo, "seed ledger")
    _write(repo, "src/pkg/mod.py", COMMENT_ONLY_AFTER)
    _write(repo, ".harness/checkpoints.md", "seed\n- checkpoint 001\n")
    sha = _commit_all(repo, f"harness({TASK_ID}): cosmetic + checkpoint")
    _cosmetic_task(harness_dir, [sha])
    assert _understated(harness_dir, repo) == []


def test_an_unloadable_allowlist_exempts_only_the_floor(tmp_path: Path) -> None:
    """version != 1 -> `load_attestation_allowlist` yields no patterns
    (`attestation.allowlist_unloadable` explains it elsewhere); the same
    checkpoint ride-along is now judged by `classify`, which fails closed."""
    repo = _seeded_repo(tmp_path)
    harness_dir = _ledger(repo, [], [], kind="feature", task_tier="cosmetic", analysis_tier=None)
    (harness_dir / "attestation-paths.yaml").write_text(
        "version: 2\npatterns:\n- '^\\.harness/checkpoints\\.md$'\n", encoding="utf-8"
    )
    _cosmetic_task(harness_dir, [])
    _write(repo, ".harness/checkpoints.md", "seed\n")
    _commit_all(repo, "seed ledger")
    _write(repo, ".harness/checkpoints.md", "seed\n- checkpoint 001\n")
    sha = _commit_all(repo, f"harness({TASK_ID}): checkpoint only")
    _cosmetic_task(harness_dir, [sha])
    findings = _understated(harness_dir, repo)
    assert [f.check_id for f in findings] == ["analysis.tier_understated"], [str(f) for f in findings]
    assert ".harness/checkpoints.md" in findings[0].message, findings[0].message


def test_a_never_cosmetic_path_is_named_with_its_rule(tmp_path: Path) -> None:
    """A comment-only edit under tests/ is still not cosmetic (fix 16 §3 path
    rule); the verdict has no first difference, so the reason names the rule."""
    repo = _seeded_repo(tmp_path)
    harness_dir = _ledger(repo, [], [], kind="feature", task_tier="cosmetic", analysis_tier=None)
    _cosmetic_task(harness_dir, [])
    _write(repo, "tests/test_x.py", "# before\n")
    _commit_all(repo, "seed test")
    _write(repo, "tests/test_x.py", "# after\n")
    sha = _commit_all(repo, f"harness({TASK_ID}): comment in a test")
    _cosmetic_task(harness_dir, [sha])
    findings = _understated(harness_dir, repo)
    assert len(findings) == 1, [str(f) for f in findings]
    verdict = _verdict_for(repo, sha, "tests/test_x.py")
    assert not verdict.ok and verdict.first_difference is None, verdict
    assert "tests/test_x.py" in findings[0].message and verdict.reason in findings[0].message, (verdict, findings[0].message)


# --- status, range, disposition, other tiers ----------------------------------------------


def test_cosmetic_is_judged_at_any_status_with_resolvable_commits(tmp_path: Path) -> None:
    """Unlike light's bounds (the diff can still grow), a non-cosmetic verdict
    is monotone — an in-progress task already ships the behaviour change."""
    repo, harness_dir, sha = _cosmetic_fixture(tmp_path, LITERAL_CHANGED)
    _cosmetic_task(harness_dir, [sha], status="in-progress")
    findings = _understated(harness_dir, repo)
    assert [f.check_id for f in findings] == ["analysis.tier_understated"], [str(f) for f in findings]


def test_an_unenumerable_range_fails_closed(tmp_path: Path) -> None:
    """A root commit has no `^`: `classify_diff` cannot enumerate the range.
    An absent diff is not evidence of an empty one (fix 04) — a reason, not
    silence."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, "src/pkg/mod.py", COMMENT_ONLY_BEFORE)
    root = _commit_all(repo, "root")
    harness_dir = _ledger(repo, [], [], kind="feature", task_tier="cosmetic", analysis_tier=None)
    _cosmetic_task(harness_dir, [root])
    findings = _understated(harness_dir, repo)
    assert [f.check_id for f in findings] == ["analysis.tier_understated"], [str(f) for f in findings]
    assert "enumerat" in findings[0].message, findings[0].message


def test_predates_disposition_skips_the_cosmetic_verdict(tmp_path: Path) -> None:
    repo, harness_dir, sha = _cosmetic_fixture(tmp_path, LITERAL_CHANGED)
    _cosmetic_task(
        harness_dir,
        [sha],
        analysis_disposition={"kind": "predates", "reason": "grandfathered", "decided_by": "owner", "date": "2026-09-01"},
    )
    assert _understated(harness_dir, repo) == []


def test_other_tiers_are_not_judged_as_cosmetic(tmp_path: Path) -> None:
    """The same literal change at `tier: full` (and `light`, within bounds) is
    not understated — the cosmetic verdict is cosmetic's alone."""
    for tier in ("full", "light"):
        base = tmp_path / tier
        base.mkdir()
        repo, harness_dir, sha = _cosmetic_fixture(base, LITERAL_CHANGED)
        _cosmetic_task(harness_dir, [sha], tier=tier)
        assert _understated(harness_dir, repo) == [], (tier, [str(f) for f in _understated(harness_dir, repo)])


def test_run_all_reports_one_finding_with_every_reason(tmp_path: Path) -> None:
    """A cosmetic task that ALSO wrote a `kind: defect` analysis and shipped
    a literal change: ONE `analysis.tier_understated` (R-B) carrying both the
    defect reason and the cosmetic verdict."""
    repo = _seeded_repo(tmp_path)
    _write(repo, "src/pkg/mod.py", LITERAL_CHANGED)
    sha = _commit_all(repo, f"harness({TASK_ID}): a literal change")
    harness_dir = _ledger(repo, [sha], ["src/pkg/mod.py"], kind="defect", task_tier="cosmetic", analysis_tier=None)
    findings = _run_all_understated(harness_dir, repo)
    assert len(findings) == 1, [str(f) for f in findings]
    assert "defect" in findings[0].message and "src/pkg/mod.py" in findings[0].message, findings[0].message
