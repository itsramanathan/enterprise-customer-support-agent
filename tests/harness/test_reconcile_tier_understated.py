"""R-B (batch integration, 2026-09-05): ONE emitter of `analysis.tier_understated`.

Wave 1 landed two: S4 (`check_analysis_sites_touched`: `light` + >2 files /
heavy path / defect kind) and S6 (`check_analysis_defects`: `light` +
defect). A `light` defect task was reported twice, with two messages. And
both only asked "is it light?" — a `kind: defect` analysis on a task
declared `tier: cosmetic` or `tier: exempt` was silent everywhere (S2
skips those tiers before lint runs, S3 skips them, S4/S6 only enter on
`light`).

Now: one function, one finding per task, the message lists EVERY reason;
for a defect, understated = effective tier != `full`, not = `light`.

Every test builds its own throwaway repo + ledger under tmp_path.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from tests.invariants._discovery import CANONICAL_CATEGORIES
from tools.harness import check
from tools.harness._store import write_yaml_atomic

TASK_ID = "TASK-0042"
REPRO_FILE = "tests/test_repro.py"
REPRO = f"{REPRO_FILE}::test_the_defect_reproduces"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(repo: Path, rel: str, content: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _repo(tmp_path: Path, impl_files: list[str]) -> tuple[Path, list[str]]:
    """seed -> RED (reproduction test) -> GREEN (impl_files). Returns (repo,
    [red, green])."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _write(repo, "README.md", "seed\n")
    _commit_all(repo, "seed")
    _write(repo, REPRO_FILE, "def test_the_defect_reproduces():\n    assert False\n")
    red = _commit_all(repo, f"harness({TASK_ID}): RED — the defect reproduces")
    for rel in impl_files:
        _write(repo, rel, f"impl: {rel}\n")
    green = _commit_all(repo, f"harness({TASK_ID}): GREEN — fixed")
    return repo, [red, green]


def _analysis(sites: list[str], *, kind: str, tier: str | None) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": TASK_ID,
        "kind": kind,
        "why": {
            "statement": "the root cause",
            "evidence": ["docs/x.md"],
            "reproduction": REPRO if kind == "defect" else None,
        },
        "class": "the class",
        "impact": {
            "sites": [{"path": p, "role": "primary", "in_scope": True} for p in sites],
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0001"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "close the class",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }
    if tier is not None:
        doc["tier"] = tier
    return doc


def _ledger(
    repo: Path, commits: list[str], sites: list[str], *, kind: str, task_tier: str | None, analysis_tier: str | None
) -> Path:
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
    task: dict[str, Any] = {
        "id": TASK_ID,
        "phase": 2,
        "status": "complete",
        "agent": "impl-agent",
        "predicted_files": sorted(sites),
        "commits": commits,
        "gates": {},
    }
    if task_tier is not None:
        task["tier"] = task_tier
    _write_yaml(harness_dir / "tasks" / f"{TASK_ID}.yaml", task)
    write_yaml_atomic(
        harness_dir / "tasks" / f"{TASK_ID}.analysis.yaml", _analysis(sites, kind=kind, tier=analysis_tier)
    )
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    _write_yaml(
        harness_dir / "learned" / "repo-model" / "index.yaml",
        {"discovery_categories": {category: {"present": False} for category in CANONICAL_CATEGORIES}},
    )
    (harness_dir / "attestation-paths.yaml").write_text("version: 1\npatterns: []\n", encoding="utf-8")
    return harness_dir


def _understated(harness_dir: Path, repo: Path) -> list[check.Finding]:
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    return [f for f in findings if f.check_id == "analysis.tier_understated"]


# --- one finding per task, every reason in it -------------------------------------


def test_a_light_defect_task_is_reported_exactly_once(tmp_path: Path) -> None:
    repo, commits = _repo(tmp_path, ["src/a.py"])
    harness_dir = _ledger(repo, commits, ["src/a.py", REPRO_FILE], kind="defect", task_tier="light", analysis_tier="light")

    findings = _understated(harness_dir, repo)
    assert len(findings) == 1, [str(f) for f in findings]
    assert findings[0].blocking and findings[0].record == TASK_ID
    assert "defect" in findings[0].message


def test_the_one_message_lists_every_reason(tmp_path: Path) -> None:
    """light + defect + a 4-file diff: one finding, both reasons named."""
    repo, commits = _repo(tmp_path, ["src/a.py", "src/b.py", "src/c.py"])
    sites = ["src/a.py", "src/b.py", "src/c.py", REPRO_FILE]
    harness_dir = _ledger(repo, commits, sites, kind="defect", task_tier="light", analysis_tier="light")

    findings = _understated(harness_dir, repo)
    assert len(findings) == 1, [str(f) for f in findings]
    assert "defect" in findings[0].message
    assert re.search(r"\b4 files\b", findings[0].message), findings[0].message


# --- a defect is understated at ANY tier below full ---------------------------------


def test_a_defect_declared_cosmetic_or_exempt_on_the_task_record_is_understated(tmp_path: Path) -> None:
    for tier in ("cosmetic", "exempt"):
        base = tmp_path / tier
        base.mkdir()
        repo, commits = _repo(base, ["src/a.py"])
        harness_dir = _ledger(repo, commits, ["src/a.py", REPRO_FILE], kind="defect", task_tier=tier, analysis_tier=None)

        findings = _understated(harness_dir, repo)
        assert len(findings) == 1, (tier, [str(f) for f in findings])
        assert "defect" in findings[0].message and tier in findings[0].message, findings[0].message


def test_a_full_defect_and_a_light_feature_within_bounds_are_clean(tmp_path: Path) -> None:
    repo, commits = _repo(tmp_path, ["src/a.py"])
    harness_dir = _ledger(repo, commits, ["src/a.py", REPRO_FILE], kind="defect", task_tier="full", analysis_tier="full")
    assert _understated(harness_dir, repo) == []

    base = tmp_path / "feature"
    base.mkdir()
    repo, commits = _repo(base, ["src/a.py"])
    harness_dir = _ledger(repo, commits, ["src/a.py", REPRO_FILE], kind="feature", task_tier="light", analysis_tier="light")
    assert _understated(harness_dir, repo) == []


# --- structural guard: one emitter ---------------------------------------------------


def test_check_py_emits_the_finding_from_exactly_one_place() -> None:
    """Behavioural siblings above prove the dedupe matters; this pins that
    it stays one function, not two emitters that happen to agree today."""
    source = (Path(check.__file__)).read_text(encoding="utf-8")
    # `Finding(blocking, check_id, record, msg)` — count constructor calls
    # carrying this id (one- or multi-line); prose mentions do not count.
    finding_calls = re.findall(r'Finding\(\s*True,\s*"analysis\.tier_understated"', source)
    assert len(finding_calls) == 1, f"{len(finding_calls)} emitters of analysis.tier_understated in check.py"
