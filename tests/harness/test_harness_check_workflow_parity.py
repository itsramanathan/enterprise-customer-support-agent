"""Harness batch [P-CI] — `.github/workflows/harness-check.yml` runs check.py
itself as the gate, and the workflow file cannot drift from check.py's
delegation vocabulary.

History this pins: the Enforce step used to run a pytest nodeid
(`test_check_against_real_repo_produces_no_findings_beyond_sanctioned_exceptions`)
that was removed when the real-repo property moved INTO check.py
(tests/harness/test_check.py, the comment block on why it moved). pytest
exited 4 (usage error), the Report step was `continue-on-error: true`, and
so no CI step evaluated a single finding — the enforcing step was red for a
reason unrelated to the ledger, for months, unnoticed because no PR was ever
opened (docs/controlplane/architecture-map.md §8.13). The class is R1's
(test_developer_loop_ci_parity.py): a CI command list and the source it
names, hand-maintained separately, with nothing mechanical holding them
together.

What this module holds together, both read from the files rather than
retyped here:

- the Enforce step's `run:` is `python3 -m tools.harness.check` with
  `--delegate-proof-kinds` passed EXACTLY once, its kinds being every key of
  `check.DELEGATABLE_PROOF_KINDS` (imported — S1's own note on the
  integration report), never `--write`, and nothing else; no step in the job
  is `continue-on-error`, and exactly one step runs check.py (the Report
  step is gone);
- each CI job check.py names as the carrier of a delegated proof kind
  (`DELEGATABLE_PROOF_KINDS` values, `"<workflow name> / <job id>"`) exists
  in a workflow file — a renamed job would otherwise leave `proof.delegated`
  pointing at nothing;
- the checkout fetches full history (check.py resolves commit shas) at the
  PR head, not the synthetic merge commit no ledger record can name;
- the three caller workflows can be run by hand (`workflow_dispatch`).

The behavioural sibling (fix 12 pairing) takes the Enforce step's argv AS
WRITTEN in the workflow and drives `check.main` with it against a fixture
ledger, proving the command line actually delegates every delegatable kind
and executes nothing else — the same recorder discipline as S1's tests.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools.harness import check
from tests.harness.test_check_delegate_proof_kinds import (
    _browser_inv,
    _clean_fixture,
    _infra_inv,
    _install,
    _static_inv,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
HARNESS_CHECK_PATH = WORKFLOWS_DIR / "harness-check.yml"
CALLER_WORKFLOWS = ("python-ci.yml", "frontend-ci.yml", "harness-gate.yml")

CHECK_MODULE_PREFIX = ["python3", "-m", "tools.harness.check"]
DELEGATE_FLAG = "--delegate-proof-kinds"
PR_HEAD_REF = "${{ github.event.pull_request.head.sha || github.sha }}"


def _load_workflow(name: str) -> dict[Any, Any]:
    """Keys are `Any`, not `str`: PyYAML (YAML 1.1) reads the bare key `on`
    as the boolean True."""
    loaded = yaml.safe_load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{name} did not parse to a mapping"
    return loaded


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    """The `on:` mapping, under whichever key PyYAML filed it (see _load_workflow)."""
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict), f"workflow `on:` is not a mapping: {triggers!r}"
    return triggers


def _harness_check_steps() -> list[dict[str, Any]]:
    workflow = _load_workflow("harness-check.yml")
    jobs = workflow.get("jobs") or {}
    assert "harness-check" in jobs, f"no `harness-check` job in {HARNESS_CHECK_PATH}: {sorted(jobs)}"
    steps = jobs["harness-check"].get("steps") or []
    assert steps, "harness-check job has no steps"
    return list(steps)


def _check_invocations(steps: list[dict[str, Any]]) -> list[list[str]]:
    """Every step whose `run:` invokes tools.harness.check, as shlex tokens.
    `uses:` steps have no `run` key — `.get`, never `[]`, so a workflow with
    no such step fails on the assertion in the caller, not on a KeyError."""
    found: list[list[str]] = []
    for step in steps:
        run = step.get("run")
        if not isinstance(run, str):
            continue
        tokens = shlex.split(run)
        if "tools.harness.check" in tokens:
            found.append(tokens)
    return found


def _enforce_argv() -> list[str]:
    """The ONE check.py invocation in harness-check.yml, as argv."""
    invocations = _check_invocations(_harness_check_steps())
    assert len(invocations) == 1, (
        f"expected exactly one step in harness-check.yml to run `python3 -m tools.harness.check`, "
        f"found {len(invocations)}: {invocations!r}"
    )
    return invocations[0]


def _delegated_kinds(argv: list[str]) -> list[str]:
    """Tokens following every `--delegate-proof-kinds` occurrence, split on
    commas, in order and WITHOUT de-duplication (so a repeated kind shows)."""
    kinds: list[str] = []
    for i, token in enumerate(argv):
        if token == DELEGATE_FLAG:
            assert i + 1 < len(argv), f"{DELEGATE_FLAG} has no value in {argv!r}"
            kinds.extend(t.strip() for t in argv[i + 1].split(","))
        elif token.startswith(DELEGATE_FLAG + "="):
            kinds.extend(t.strip() for t in token.split("=", 1)[1].split(","))
    return kinds


# --- the Enforce step ---------------------------------------------------------------


def test_enforce_step_runs_check_and_delegates_every_delegatable_kind_exactly_once() -> None:
    """The Enforce `run:` IS `python3 -m tools.harness.check --delegate-proof-kinds <every key of
    DELEGATABLE_PROOF_KINDS>` — flag once, no --write, nothing else. Paired with the behavioural
    test below, which drives check.main with this very argv."""
    argv = _enforce_argv()
    assert argv[: len(CHECK_MODULE_PREFIX)] == CHECK_MODULE_PREFIX, argv

    flag_occurrences = [t for t in argv if t == DELEGATE_FLAG or t.startswith(DELEGATE_FLAG + "=")]
    assert len(flag_occurrences) == 1, (
        f"{DELEGATE_FLAG} must be passed exactly once (repeats union, but a single comma list is the "
        f"documented shape and the one the behavioural sibling proves): {argv!r}"
    )
    kinds = _delegated_kinds(argv)
    assert sorted(kinds) == sorted(check.DELEGATABLE_PROOF_KINDS), (
        f"harness-check has neither a compose Postgres nor Playwright, so it must delegate EVERY kind "
        f"check.py can delegate, each once: workflow delegates {kinds!r}, "
        f"check.DELEGATABLE_PROOF_KINDS = {sorted(check.DELEGATABLE_PROOF_KINDS)!r}"
    )
    assert "--write" not in argv, f"CI must never stamp the ledger: {argv!r}"

    expected = [*CHECK_MODULE_PREFIX, DELEGATE_FLAG, ",".join(kinds)]
    assert argv == expected, f"unexpected extra tokens in the Enforce command: {argv!r} != {expected!r}"


def test_enforce_is_the_only_check_step_and_nothing_in_the_job_is_continue_on_error() -> None:
    """The Report step (`continue-on-error: true`, `python3 -m tools.harness.check` for
    diagnostics) is gone: with check.py itself as the gate a second, exit-code-ignored run
    is pure duplication and the `continue-on-error` it needed is exactly the mechanism
    that hid the dead-nodeid Enforce step. Paired with the behavioural enforce test below."""
    steps = _harness_check_steps()
    assert len(_check_invocations(steps)) == 1, [s.get("name") or s.get("uses") for s in steps]
    tolerant = [s.get("name") or s.get("uses") for s in steps if s.get("continue-on-error")]
    assert tolerant == [], f"steps with continue-on-error in harness-check.yml: {tolerant!r}"


def test_enforce_argv_from_the_workflow_delegates_every_kind_and_executes_nothing_delegated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Behavioural sibling: the workflow's Enforce argv, fed to check.main, delegates every
    kind in DELEGATABLE_PROOF_KINDS (each emits the exact `proof.delegated` WARN line naming
    its carrier job), leaves the static proof running, never consults the infra probe, and
    exits 0 on a clean ledger. Mutating check.py's delegation branch, or the workflow's flag,
    fails this."""
    argv = _enforce_argv()
    assert argv[: len(CHECK_MODULE_PREFIX)] == CHECK_MODULE_PREFIX, argv
    extra = argv[len(CHECK_MODULE_PREFIX) :]

    invariants = {"infra": _infra_inv(), "browser": _browser_inv(proof_kind="browser")}
    assert set(invariants) == set(check.DELEGATABLE_PROOF_KINDS), (
        "fixture covers a different kind set than check.DELEGATABLE_PROOF_KINDS — extend the fixture"
    )
    static = _static_inv()
    harness_dir = _clean_fixture(tmp_path, [*invariants.values(), static])
    recorder = _install(monkeypatch, infra_consultable=False)

    rc = check.main(["--harness-dir", str(harness_dir), "--repo-root", str(tmp_path), *extra])
    out = capsys.readouterr().out

    assert rc == 0, out
    assert recorder.paths == [static["proof"]["path"]], recorder.paths
    for kind, job in check.DELEGATABLE_PROOF_KINDS.items():
        expected_line = str(
            check.Finding(
                False,
                "proof.delegated",
                invariants[kind]["id"],
                check.PROOF_DELEGATED_MESSAGE.format(proof_kind=kind, job=job),
            )
        )
        assert expected_line in out, f"missing {expected_line!r} in:\n{out}"
    assert f"0 blocking finding(s), {len(check.DELEGATABLE_PROOF_KINDS)} warning(s)" in out


# --- the delegate jobs check.py names must exist -----------------------------------------


def test_every_delegate_job_named_by_check_exists_in_a_workflow() -> None:
    """`proof.delegated` says "delegated to <workflow name> / <job id>". Each such job must
    exist, or the audit trail names a job nobody runs. Paired with the behavioural
    delegates test above (which prints those very job names)."""
    workflows = {name: _load_workflow(name) for name in CALLER_WORKFLOWS}
    for kind, job_ref in check.DELEGATABLE_PROOF_KINDS.items():
        workflow_name, _, job_id = job_ref.partition(" / ")
        assert workflow_name and job_id, f"DELEGATABLE_PROOF_KINDS[{kind!r}] = {job_ref!r} is not '<workflow> / <job>'"
        matching = [n for n, wf in workflows.items() if wf.get("name") == workflow_name]
        assert matching, f"no workflow named {workflow_name!r} under {WORKFLOWS_DIR} (for kind {kind!r})"
        jobs = workflows[matching[0]].get("jobs") or {}
        assert job_id in jobs, f"workflow {matching[0]} has no job {job_id!r} (for kind {kind!r}): {sorted(jobs)}"
        assert "harness-check" in jobs and jobs[job_id].get("needs") in ("harness-check", ["harness-check"]), (
            f"{matching[0]}:{job_id} must `needs: harness-check` — the ledger gate runs first"
        )


# --- checkout: full history at the PR head ------------------------------------------------


def test_checkout_fetches_full_history_at_the_pr_head() -> None:
    """structural-only: GitHub Actions checkout configuration has no local runtime to
    exercise. check.py resolves every commit sha a ledger record names (commits.unreachable,
    analysis anchors, gate head_sha) — a shallow clone makes those findings fire on history
    that exists; and `pull_request` runs check out a synthetic merge commit whose sha no
    record can name, so the ref must be the PR head."""
    steps = _harness_check_steps()
    checkouts = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert len(checkouts) == 1, [s.get("uses") for s in steps]
    with_ = checkouts[0].get("with") or {}
    assert with_.get("fetch-depth") == 0, f"checkout must set fetch-depth: 0, got with: {with_!r}"
    assert with_.get("ref") == PR_HEAD_REF, f"checkout must set ref: {PR_HEAD_REF!r}, got with: {with_!r}"


# --- workflow_dispatch on the caller workflows ---------------------------------------------


def test_every_caller_workflow_can_be_dispatched_by_hand() -> None:
    """structural-only: a workflow trigger has no local runtime to exercise. Every commit in
    this project has gone directly to dev/main or sat on phase-2 with no PR, so the gate has
    never actually run; `workflow_dispatch` lets the owner run it against any ref on demand."""
    for name in CALLER_WORKFLOWS:
        triggers = _triggers(_load_workflow(name))
        assert "workflow_dispatch" in triggers, f"{name} `on:` lacks workflow_dispatch: {sorted(triggers)}"
        jobs = _load_workflow(name).get("jobs") or {}
        assert jobs.get("harness-check", {}).get("uses") == "./.github/workflows/harness-check.yml", (
            f"{name} no longer calls harness-check.yml first: {jobs.get('harness-check')!r}"
        )
