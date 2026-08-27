"""Fix 01 — attestation-aware gate freshness.

Closes D6: a commit that is ATTESTATION only (records evidence/learning
about the code, e.g. a task-ledger write, a dream doc, a harness design
doc) must not stale a gate's recorded `head_sha`, but a commit that touches
anything else — even alongside an attestation path — must. The allowlist
that defines "attestation" is `.harness/attestation-paths.yaml`
(`docs/harness-fixes/01-attestation-freshness.md`); `LEDGER_TASK_RECORD_RE`
stays the unconditional floor so a missing/malformed allowlist degrades to
today's narrower behavior rather than widening silently.

Uses the same throwaway-git-repo fixture style as test_gate_provenance.py.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from tools.harness import _gate_provenance as gp


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head_sha(cwd: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo(path: Path) -> None:
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str) -> str:
    _git(["add", "."], path)
    _git(["commit", "-q", "-m", message], path)
    return _head_sha(path)


def _repo_with_base(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    (repo / ".harness" / "tasks").mkdir(parents=True)
    (repo / ".harness" / "tasks" / "TASK-0001.yaml").write_text("id: TASK-0001\n", encoding="utf-8")
    head = _commit_all(repo, "base")
    return repo, head


DEFAULT_ALLOWLIST = """\
version: 1
patterns:
  - '^\\.harness/tasks/TASK-\\d{4}\\.yaml$'
  - '^\\.harness/learned/experiences/EXP-\\d{4}\\.yaml$'
  - '^\\.harness/checkpoints\\.md$'
  - '^docs/dreams/[^/]+\\.md$'
  - '^docs/harness-[^/]+\\.md$'
  - '^docs/harness-fixes/[^/]+\\.md$'
"""


def _write_allowlist(repo: Path, content: str = DEFAULT_ALLOWLIST) -> None:
    (repo / ".harness" / "attestation-paths.yaml").write_text(content, encoding="utf-8")


def _write(repo: Path, rel_path: str, content: str = "x\n") -> None:
    path = repo / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# 1. Gate recorded at C1; C2 touches only an attestation-allowlisted path -> fresh.
def test_attestation_only_commit_after_allowlist_is_fresh(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo)
    _commit_all(repo, "add attestation-paths.yaml")  # counts as non-attestation itself; re-anchor below
    anchor = _head_sha(repo)
    _write(repo, "docs/dreams/x.md")
    new_head = _commit_all(repo, "dream doc")

    result = gp.recorded_head_is_fresh_detailed(anchor, new_head, repo)
    assert result.fresh is True, result.reason
    assert gp.recorded_head_is_fresh(anchor, new_head, repo) is True


# 2. C2 touches an attestation path AND src/x.py -> stale; reason names C2 and src/x.py.
def test_commit_touching_attestation_path_and_code_is_stale(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo)
    anchor = _commit_all(repo, "add attestation-paths.yaml")
    _write(repo, "docs/dreams/x.md")
    _write(repo, "src/x.py")
    new_head = _commit_all(repo, "dream doc + code")

    result = gp.recorded_head_is_fresh_detailed(anchor, new_head, repo)
    assert result.fresh is False
    assert result.offending is not None
    offending_sha, offending_path = result.offending
    assert offending_sha == new_head
    assert offending_path == "src/x.py"
    assert new_head in result.reason
    assert "src/x.py" in result.reason


# 3. C2 touches tools/harness/anything.py -> stale.
def test_commit_touching_tools_harness_is_stale(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo)
    anchor = _commit_all(repo, "add attestation-paths.yaml")
    _write(repo, "tools/harness/anything.py")
    new_head = _commit_all(repo, "touch tooling")

    assert gp.recorded_head_is_fresh(anchor, new_head, repo) is False


# 4. C2 touches a *.risk.yaml -> stale (risk evidence is not attestation).
def test_commit_touching_risk_yaml_is_stale(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo)
    anchor = _commit_all(repo, "add attestation-paths.yaml")
    _write(repo, ".harness/tasks/TASK-0099.risk.yaml", "evidence: []\n")
    new_head = _commit_all(repo, "add risk yaml")

    assert gp.recorded_head_is_fresh(anchor, new_head, repo) is False


# 5. Allowlist file absent -> only the floor applies.
def test_allowlist_absent_uses_floor_only(tmp_path):
    repo, head = _repo_with_base(tmp_path)

    _write(repo, "docs/dreams/x.md")
    dream_head = _commit_all(repo, "dream doc, no allowlist present")
    assert gp.recorded_head_is_fresh(head, dream_head, repo) is False

    _write(repo, ".harness/tasks/TASK-0001.yaml", "id: TASK-0001\nstatus: gated\n")
    task_head = _commit_all(repo, "update TASK-0001.yaml")
    assert gp.recorded_head_is_fresh(dream_head, task_head, repo) is True

    result = gp.load_attestation_allowlist(repo)
    assert result.loadable is False
    assert result.patterns == ()


# 6. Allowlist file malformed / version: 2 -> same as absent.
def test_allowlist_malformed_uses_floor_only(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo, "version: 2\npatterns: []\n")
    anchor = _commit_all(repo, "add malformed (wrong version) allowlist")

    _write(repo, "docs/dreams/x.md")
    dream_head = _commit_all(repo, "dream doc")
    assert gp.recorded_head_is_fresh(anchor, dream_head, repo) is False

    result = gp.load_attestation_allowlist(repo)
    assert result.loadable is False


def test_allowlist_unparsable_yaml_uses_floor_only(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo, "not: [valid: yaml\n")
    anchor = _commit_all(repo, "add unparsable allowlist")

    _write(repo, "docs/dreams/x.md")
    dream_head = _commit_all(repo, "dream doc")
    assert gp.recorded_head_is_fresh(anchor, dream_head, repo) is False

    result = gp.load_attestation_allowlist(repo)
    assert result.loadable is False


# 7. Allowlist contains a forbidden pattern ('^src/.*') -> that pattern is
# ignored entirely; a commit touching only src/x.py must still be stale.
def test_forbidden_pattern_in_allowlist_is_ignored(tmp_path):
    repo, head = _repo_with_base(tmp_path)
    _write_allowlist(repo, "version: 1\npatterns:\n  - '^src/.*'\n")
    anchor = _commit_all(repo, "add allowlist with forbidden pattern")

    _write(repo, "src/x.py")
    new_head = _commit_all(repo, "touch src")
    assert gp.recorded_head_is_fresh(anchor, new_head, repo) is False

    result = gp.load_attestation_allowlist(repo)
    assert result.loadable is True
    assert len(result.patterns) == 0
    assert any(pattern == "^src/.*" for pattern, _probe in result.forbidden)


# 8. Every pattern in the REAL .harness/attestation-paths.yaml fails to
# match every forbidden probe path — parametrised over the forbidden list.
def test_real_allowlist_patterns_never_match_forbidden_paths():
    repo_root = Path(__file__).resolve().parents[2]
    result = gp.load_attestation_allowlist(repo_root)
    assert result.loadable is True, result.error
    assert result.forbidden == (), result.forbidden
    for pattern in result.patterns:
        for probe in gp.FORBIDDEN_PROBE_PATHS:
            assert pattern.match(probe) is None, (pattern.pattern, probe)
