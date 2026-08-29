"""The verification engine wrapper (design.md §6).

`check.run_all` over the real repository takes roughly 145 seconds, so it is
never exercised here: `run_all` is monkeypatched and the tests assert the
wrapper's own contract — that it is called with `write=False` and explicit
`repo_root`/`harness_dir`, that its findings are grouped per record, and that
the result is cached on (HEAD, newest ledger mtime) so a page render does not
re-run it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane import verifier as verifier_mod
from tools.controlplane.model import Unavailable
from tools.harness.check import Finding


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace check.run_all with a recorder returning two findings."""
    recorded: list[dict[str, Any]] = []

    def fake_run_all(harness_dir: Path, **kwargs: Any) -> list[Finding]:
        recorded.append({"harness_dir": harness_dir, **kwargs})
        return [
            Finding(True, "entailment.complete", "TASK-0001", "status contradicts its gates"),
            Finding(False, "limitation.open", "LIM-x", "a known limit is still open"),
        ]

    monkeypatch.setattr(verifier_mod.check, "run_all", fake_run_all)
    return recorded


def _ready_repo(repo: FixtureRepo) -> FixtureRepo:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat")
    repo.write_task("TASK-0001", status="verified", gates=repo.full_gates(head_sha=sha))
    repo.commit(message="harness(gates): TASK-0001 gated")
    return repo


def test_run_all_is_called_with_write_false_and_explicit_roots(
    repo: FixtureRepo, calls: list[dict[str, Any]]
) -> None:
    _ready_repo(repo)
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    cache.refresh_sync()

    assert len(calls) == 1
    call = calls[0]
    assert call["write"] is False
    assert call["repo_root"] == repo.root
    assert call["harness_dir"] == repo.harness_dir


def test_findings_are_counted_and_grouped_per_record(
    repo: FixtureRepo, calls: list[dict[str, Any]]
) -> None:
    _ready_repo(repo)
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    result = cache.refresh_sync()

    assert result.available is True
    assert result.blocking == 1
    assert result.warnings == 1
    assert result.findings_by_record["TASK-0001"] == ("entailment.complete",)
    # Warnings are not promoted into the per-record blocking map: only a
    # blocking finding may overlay a task to NEEDS_HUMAN (design.md §3.9).
    assert "LIM-x" not in result.findings_by_record
    assert result.head_sha == repo.head()


def test_the_result_is_cached_on_head_and_ledger_mtime(
    repo: FixtureRepo, calls: list[dict[str, Any]]
) -> None:
    _ready_repo(repo)
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    cache.refresh_sync()
    cache.result()
    cache.result()
    assert len(calls) == 1, "a cached result must not re-run the engine"


def test_a_new_commit_invalidates_the_cache(
    repo: FixtureRepo, calls: list[dict[str, Any]]
) -> None:
    _ready_repo(repo)
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    cache.refresh_sync()
    repo.commit({"src/b.py": "b\n"}, message="feat: b")
    stale = cache.result()
    assert stale.available is False
    assert "HEAD has moved" in stale.reason


def test_an_engine_crash_becomes_unavailable_not_a_traceback(
    repo: FixtureRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_repo(repo)

    def boom(harness_dir: Path, **kwargs: Any) -> list[Finding]:
        raise RuntimeError("the engine exploded")

    monkeypatch.setattr(verifier_mod.check, "run_all", boom)
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    result = cache.refresh_sync()

    assert result.available is False
    assert "the engine exploded" in result.reason
    assert isinstance(result.head_sha, Unavailable)


def test_before_any_run_the_result_is_unavailable_with_a_reason(repo: FixtureRepo) -> None:
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    result = cache.result()
    assert result.available is False
    assert result.reason


def test_a_background_run_reports_running_then_completes(
    repo: FixtureRepo, calls: list[dict[str, Any]]
) -> None:
    _ready_repo(repo)
    cache = verifier_mod.VerifierCache(repo_root=repo.root, harness_dir=repo.harness_dir)
    cache.start_background()
    cache.join(timeout=30)
    assert cache.result().available is True
    assert len(calls) == 1
