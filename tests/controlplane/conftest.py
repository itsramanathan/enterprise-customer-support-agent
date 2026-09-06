"""Fixture builder: a REAL git repository with a minimal `.harness/` ledger.

Nothing here fakes git. The control plane's whole job is to re-derive facts
from git and the filesystem, so a fixture that stubbed `git` would only ever
test the stubs. Every commit is made with fixed author/committer dates and an
isolated git config, so the shas — and therefore the derived event ids — are
deterministic across machines and runs.

`.harness/tasks/SCHEMA.yaml` is copied from this repository (located relative
to this file, never a hardcoded checkout path) so a schema change is felt by
these tests rather than silently diverging from them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import pytest
import yaml

# tests/controlplane/conftest.py -> tests/controlplane -> tests -> repo root
REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_SOURCE = REPO_ROOT / ".harness" / "tasks" / "SCHEMA.yaml"

# A base timestamp far enough in the past that nothing in a fixture repo can
# collide with a real commit date, incremented one minute per commit.
_BASE_EPOCH = 1_700_000_000

MINIMAL_ATTESTATION_PATHS = {
    "version": 1,
    "patterns": [
        r"^\.harness/tasks/TASK-\d{4}\.yaml$",
        r"^docs/dreams/[^/]+\.md$",
    ],
}


def gate_block(
    *,
    status: str = "pass",
    base_sha: str = "",
    head_sha: str = "",
    tree_clean: bool = True,
    command: str = "python3 -m pytest -q",
    evidence: str = "1 passed in 0.10s",
    evidence_digest: str = "0" * 64,
    ran_at: str = "2026-08-29T09:00:00+00:00",
    reviewer: str | None = None,
    implementer: str | None = None,
    diff_sha256: str | None = None,
    reason_code: str | None = None,
    drop: tuple[str, ...] = (),
) -> dict[str, Any]:
    """One `gates.<name>` block with a complete provenance field set.

    `drop` removes named fields, which is how a test constructs the
    "provenance-incomplete claimed pass" the harness calls an assertion
    rather than a pass.
    """
    block: dict[str, Any] = {
        "status": status,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "tree_clean": tree_clean,
        "command": command,
        "evidence": evidence,
        "evidence_digest": evidence_digest,
        "ran_at": ran_at,
    }
    if reviewer is not None:
        block["reviewer"] = reviewer
    if implementer is not None:
        block["implementer"] = implementer
    if diff_sha256 is not None:
        block["diff_sha256"] = diff_sha256
    if reason_code is not None:
        block["reason_code"] = reason_code
    for key in drop:
        block.pop(key, None)
    return block


@dataclass
class FixtureRepo:
    """A real git repo under tmp_path, plus helpers to write ledger records."""

    root: Path
    _commit_index: int = field(default=0, repr=False)

    # --- git ------------------------------------------------------------

    @property
    def harness_dir(self) -> Path:
        return self.root / ".harness"

    def _env(self) -> dict[str, str]:
        stamp = f"{_BASE_EPOCH + self._commit_index * 60} +0000"
        env = dict(os.environ)
        env.update(
            {
                # Isolate from this machine's global/system git config and hooks
                # so a developer's commit.gpgsign or template dir cannot change
                # the shas these tests derive event ids from.
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_AUTHOR_NAME": "fixture-agent",
                "GIT_AUTHOR_EMAIL": "fixture-agent@example.invalid",
                "GIT_COMMITTER_NAME": "fixture-agent",
                "GIT_COMMITTER_EMAIL": "fixture-agent@example.invalid",
                "GIT_AUTHOR_DATE": stamp,
                "GIT_COMMITTER_DATE": stamp,
            }
        )
        return env

    def git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=self.root,
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def commit(
        self,
        files: Mapping[str, str] | None = None,
        *,
        message: str = "fixture commit",
        author: str | None = None,
    ) -> str:
        """Write `files` (path -> text, relative to the repo root) and commit.

        Returns the new HEAD sha. Passing no files makes an empty commit,
        which is how a test produces "a commit that touches nothing".
        """
        for rel, text in (files or {}).items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self._commit_index += 1
        env = self._env()
        if author is not None:
            env["GIT_AUTHOR_NAME"] = author
            env["GIT_COMMITTER_NAME"] = author
        subprocess.run(["git", "add", "-A"], cwd=self.root, env=env, check=True,
                       capture_output=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-q", "-m", message],
            cwd=self.root,
            env=env,
            check=True,
            capture_output=True,
        )
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str) -> None:
        self.git("branch", "-f", name, "HEAD")

    # --- ledger ---------------------------------------------------------

    def write_yaml(self, rel: str, data: Any) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return path

    def write_task(
        self,
        task_id: str,
        *,
        status: str = "complete",
        title: str = "A fixture task",
        gates: Mapping[str, dict[str, Any]] | None = None,
        commits: list[str] | None = None,
        agent: str = "fixture-implementer",
        reconciliation: dict[str, Any] | None = None,
        **extra: Any,
    ) -> Path:
        record: dict[str, Any] = {
            "id": task_id,
            "phase": 2,
            "title": title,
            "status": status,
            "user_outcome": f"{task_id} does what it says",
            "agent": agent,
            "gates": dict(gates or {}),
            "commits": list(commits or []),
            "created_at": "2026-08-29T05:00:00Z",
            "updated_at": "2026-08-29T10:00:00Z",
        }
        if reconciliation is not None:
            record["reconciliation"] = reconciliation
        record.update(extra)
        return self.write_yaml(f".harness/tasks/{task_id}.yaml", record)

    def diff_sha256(self, base_sha: str, head_sha: str) -> str:
        """The same hash review.py records: sha256 of `git diff base..head`.

        Computed for real so the control plane's recomputation agrees; a
        hardcoded constant here would make every fixture task look like a
        forged review verdict.
        """
        import hashlib

        proc = subprocess.run(
            ["git", "diff", f"{base_sha}..{head_sha}"],
            cwd=self.root,
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        return hashlib.sha256(proc.stdout.encode("utf-8")).hexdigest()

    def full_gates(
        self, *, head_sha: str, base_sha: str | None = None, **overrides: Any
    ) -> dict[str, dict[str, Any]]:
        """All three required gates as provenance-complete passes at `head_sha`."""
        base = base_sha or head_sha
        return {
            "developer_loop": gate_block(
                base_sha=base,
                head_sha=head_sha,
                implementer="fixture-implementer",
                reason_code="proof_passed",
                **overrides.get("developer_loop", {}),
            ),
            "agentic_loop": gate_block(
                base_sha=base,
                head_sha=head_sha,
                reviewer="fixture-reviewer",
                implementer="fixture-implementer",
                diff_sha256=self.diff_sha256(base, head_sha),
                **overrides.get("agentic_loop", {}),
            ),
            "browser_qa": gate_block(
                base_sha=base,
                head_sha=head_sha,
                implementer="fixture-implementer",
                **overrides.get("browser_qa", {}),
            ),
        }


def _init_repo(root: Path) -> FixtureRepo:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(root)],
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )
    repo = FixtureRepo(root=root)
    repo.git("config", "user.name", "fixture-agent")
    repo.git("config", "user.email", "fixture-agent@example.invalid")
    repo.git("config", "commit.gpgsign", "false")

    (root / ".harness" / "tasks").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "learned" / "invariants").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "learned" / "experiences").mkdir(parents=True, exist_ok=True)
    shutil.copy(SCHEMA_SOURCE, root / ".harness" / "tasks" / "SCHEMA.yaml")
    repo.write_yaml(".harness/attestation-paths.yaml", MINIMAL_ATTESTATION_PATHS)
    repo.commit(message="fixture: seed harness ledger")
    return repo


@pytest.fixture
def make_repo(tmp_path: Path) -> Iterator[Callable[..., FixtureRepo]]:
    """Factory fixture: `make_repo()` or `make_repo("second")` for a 2nd repo."""
    made: list[FixtureRepo] = []

    def _make(name: str = "repo") -> FixtureRepo:
        repo = _init_repo(tmp_path / name)
        made.append(repo)
        return repo

    yield _make


@pytest.fixture
def repo(make_repo: Callable[..., FixtureRepo]) -> FixtureRepo:
    return make_repo()
