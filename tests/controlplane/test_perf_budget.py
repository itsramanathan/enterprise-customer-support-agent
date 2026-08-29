"""Deterministic cost budgets for the fast path (design.md §6).

These assert *work done*, not wall-clock time. A wall-time assertion on a
shared CI box is a flake generator; the thing that actually made the fast path
take 18 s on the real ledger was not slow git, it was 1,259 git subprocesses
and 496 YAML parses. Those are countable and machine-independent, so that is
what is pinned here.

The counters wrap `subprocess.run`/`subprocess.Popen` and `yaml.load`/
`yaml.safe_load` rather than any control-plane function, deliberately: a
budget expressed in terms of the implementation's own helpers stops being a
budget the moment the implementation grows a new helper.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
import yaml

from tools.controlplane import snapshot

from .conftest import FixtureRepo

TASK_COUNT = 6
REVISIONS_PER_TASK = 5


class Counters:
    def __init__(self) -> None:
        self.subprocesses = 0
        self.yaml_parses = 0
        self.argv: list[tuple[str, ...]] = []


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counters]:
    """Count every subprocess and every YAML parse inside the `with` window.

    Counting is opt-in via `counters.enabled` so that fixture construction —
    which legitimately runs dozens of `git commit` calls — is not charged to
    the snapshot's budget.
    """
    counters = Counters()
    real_run = subprocess.run
    real_popen = subprocess.Popen
    real_load = yaml.load
    real_safe_load = yaml.safe_load
    state = {"on": False}

    def _record(args: Any) -> None:
        if not state["on"]:
            return
        counters.subprocesses += 1
        if isinstance(args, (list, tuple)):
            counters.argv.append(tuple(str(a) for a in args))

    def fake_run(args: Any, *rest: Any, **kwargs: Any) -> Any:
        _record(args)
        return real_run(args, *rest, **kwargs)

    def fake_popen(args: Any, *rest: Any, **kwargs: Any) -> Any:
        _record(args)
        return real_popen(args, *rest, **kwargs)

    def fake_load(*args: Any, **kwargs: Any) -> Any:
        if state["on"]:
            counters.yaml_parses += 1
        return real_load(*args, **kwargs)

    def fake_safe_load(*args: Any, **kwargs: Any) -> Any:
        if state["on"]:
            counters.yaml_parses += 1
        return real_safe_load(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(yaml, "load", fake_load)
    monkeypatch.setattr(yaml, "safe_load", fake_safe_load)

    counters.enable = lambda: state.__setitem__("on", True)  # type: ignore[attr-defined]
    counters.disable = lambda: state.__setitem__("on", False)  # type: ignore[attr-defined]
    yield counters
    state["on"] = False


def _build_ledger(repo: FixtureRepo) -> None:
    """`TASK_COUNT` tasks, each rewritten `REVISIONS_PER_TASK` times.

    Every revision is its own commit, so the ledger's git history is the same
    shape as the real one: many revisions of a few small YAML files.
    """
    statuses = ["planned", "in_progress", "in_progress", "verified", "complete"]
    for revision in range(REVISIONS_PER_TASK):
        files: dict[str, str] = {}
        for index in range(TASK_COUNT):
            task_id = f"TASK-{index + 1:04d}"
            repo.write_task(task_id, status=statuses[revision], title=f"task {index} r{revision}")
            files[f".harness/tasks/{task_id}.yaml"] = (
                (repo.root / ".harness" / "tasks" / f"{task_id}.yaml").read_text(encoding="utf-8")
            )
        repo.commit(files, message=f"harness(gates): revision {revision}")


def _snapshot_under_budget(repo: FixtureRepo, counted: Counters) -> Any:
    counted.enable()  # type: ignore[attr-defined]
    try:
        return snapshot.build_snapshot(repo_root=repo.root)
    finally:
        counted.disable()  # type: ignore[attr-defined]


def test_fast_path_subprocess_budget_is_a_small_constant(
    repo: FixtureRepo, counted: Counters
) -> None:
    """The number of git subprocesses must not scale with commits or tasks.

    `<= 12` is not a micro-optimisation target, it is the difference between a
    batched history walk (one process) and a per-sha `git show` (one process
    per commit). At the real ledger's 833 distinct shas the per-sha shape costs
    11 s; there is no tuning that rescues it.
    """
    _build_ledger(repo)
    factory = _snapshot_under_budget(repo, counted)

    assert factory.projects, "fixture produced no project"
    assert counted.subprocesses <= 12, (
        f"{counted.subprocesses} git subprocesses for {TASK_COUNT} tasks x "
        f"{REVISIONS_PER_TASK} revisions; commands: "
        + "; ".join(" ".join(a[:4]) for a in counted.argv[:20])
    )


def test_fast_path_subprocess_budget_is_independent_of_history_length(
    make_repo: Callable[..., FixtureRepo], counted: Counters
) -> None:
    """Same ledger, twice the commits: the budget must not move.

    Asserting a constant on one fixture size cannot distinguish "batched" from
    "small enough today", so the real invariant — independence from history
    length — is measured directly.
    """
    small = make_repo("small")
    _build_ledger(small)
    _snapshot_under_budget(small, counted)
    small_count = counted.subprocesses

    counted.subprocesses = 0
    counted.argv.clear()
    big = make_repo("big")
    _build_ledger(big)
    for extra in range(10):
        big.commit(message=f"unrelated churn {extra}")
    _build_ledger(big)
    _snapshot_under_budget(big, counted)

    assert counted.subprocesses <= small_count, (
        f"history length changed the subprocess count: {small_count} -> "
        f"{counted.subprocesses}"
    )


def test_fast_path_parses_each_ledger_revision_at_most_once(
    repo: FixtureRepo, counted: Counters
) -> None:
    """A (task file, revision) blob must be parsed once per snapshot.

    Two independent walks over the same history — one reconstructing status
    events, one finding the completion commit — parsed every revision twice.
    The budget is the number of distinct pairs plus a small allowance for the
    on-disk ledger load (task/risk/analysis/schema files at HEAD).
    """
    _build_ledger(repo)
    _snapshot_under_budget(repo, counted)

    distinct_pairs = TASK_COUNT * REVISIONS_PER_TASK
    allowance = 30
    assert counted.yaml_parses <= distinct_pairs + allowance, (
        f"{counted.yaml_parses} YAML parses for {distinct_pairs} distinct "
        f"(task file, revision) pairs"
    )
