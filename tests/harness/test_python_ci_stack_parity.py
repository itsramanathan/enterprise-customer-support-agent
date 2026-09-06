"""CI wave [CI-A] — `.github/workflows/python-ci.yml`'s test-and-typecheck job
runs against the SAME environment gate.py's developer_loop runs against: the
docker-compose stack, not a hand-built imitation of it.

History this pins (probe run 33976019739 on the owner's repo): the job stood
up its own GHA `services: postgres` container and hand-copied two of the
compose `migrate` one-shot's three effects (pgvector extension, `alembic
upgrade head`) but not the third (`python -m enterprise_support_agent.api.seed`)
— 19 tests failed on `ingestion_jobs_requested_by_fkey` / "system user not
found". Six more tests spawn `npx playwright test` against the live API and
found neither node_modules nor a stack, so they reported SKIPPED-BLOCKING and
the job's own assertion step failed. And `commits.unresolvable` fired because
only harness-check.yml's checkout fetched full history. The class is R1's
(test_developer_loop_ci_parity.py) and P-CI's (test_harness_check_workflow_
parity.py): a CI environment and the thing it claims to be evidence about,
hand-maintained separately with nothing mechanical holding them together.

What this module holds together, all read from the workflow files:

- python-ci's test-and-typecheck has NO `services:` block and no alembic /
  pgvector step of its own — the environment is the compose stack;
- its "Start the compose stack" and "Wait for frontend and API health" steps
  carry the SAME `run:` text as harness-gate.yml's browser-qa job (that job
  is the canonical stack-up recipe; two copies must not drift), and the
  stack is torn down with `docker compose down -v` under `if: always()`;
- Node is set up (the 20.18.1 line the e2e suite already runs under in
  harness-gate), `npm ci` runs in `e2e/`, and Chromium is installed, so the
  tests that drive Playwright from Python actually run;
- the SKIPPED-BLOCKING assertion step survives — without it the stack could
  silently fail to come up and the job would still be green;
- `DATABASE_URL` names the compose stack's published Postgres
  (127.0.0.1:5432, compose's default credentials);
- every caller workflow's checkout fetches full history at the PR head, the
  same shape harness-check.yml already has (check.py resolves commit shas;
  `pull_request` runs otherwise check out a synthetic merge commit).

Every test here is `structural-only:` GitHub Actions configuration has no
local runtime to exercise — the workflow file IS the artifact.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
CALLER_WORKFLOWS = ("python-ci.yml", "frontend-ci.yml", "harness-gate.yml")
PR_HEAD_REF = "${{ github.event.pull_request.head.sha || github.sha }}"

STACK_UP_STEPS = ("Start the compose stack", "Wait for frontend and API health")
E2E_NODE_VERSION = "20.18.1"
COMPOSE_DATABASE_URL = "postgresql://support_agent:support_agent_dev_only@127.0.0.1:5432/support_agent"


def _load_workflow(name: str) -> dict[Any, Any]:
    """Keys are `Any`, not `str`: PyYAML (YAML 1.1) reads the bare key `on`
    as the boolean True."""
    loaded = yaml.safe_load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{name} did not parse to a mapping"
    return loaded


def _job(workflow_name: str, job_id: str) -> dict[str, Any]:
    jobs = _load_workflow(workflow_name).get("jobs") or {}
    assert job_id in jobs, f"{workflow_name} has no job {job_id!r}: {sorted(jobs)}"
    job = jobs[job_id]
    assert isinstance(job, dict), f"{workflow_name}:{job_id} is not a mapping"
    return job


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job.get("steps") or []
    assert steps, "job has no steps"
    return [s for s in steps if isinstance(s, dict)]


def _step_named(steps: list[dict[str, Any]], name: str, where: str) -> dict[str, Any]:
    matching = [s for s in steps if s.get("name") == name]
    assert len(matching) == 1, (
        f"expected exactly one step named {name!r} in {where}, found {len(matching)}: "
        f"{[s.get('name') or s.get('uses') for s in steps]!r}"
    )
    return matching[0]


def _steps_using(steps: list[dict[str, Any]], action: str) -> list[dict[str, Any]]:
    return [s for s in steps if str(s.get("uses", "")).startswith(action + "@")]


def _run_tokens(step: dict[str, Any]) -> list[str]:
    run = step.get("run")
    assert isinstance(run, str), f"step {step.get('name')!r} has no `run:`"
    return shlex.split(run)


def _test_and_typecheck() -> dict[str, Any]:
    return _job("python-ci.yml", "test-and-typecheck")


# --- the environment IS the compose stack ---------------------------------------------------


def test_python_ci_has_no_private_postgres_and_no_hand_copied_migrate_steps() -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise.
    A `services: postgres` block is a second environment: it can only be kept equal to
    the compose stack by hand, and it was not (the seed step was missing). Likewise any
    `alembic` / pgvector step in this job re-implements compose's `migrate` one-shot."""
    job = _test_and_typecheck()
    assert job.get("services") is None, (
        f"python-ci test-and-typecheck still declares its own service containers: "
        f"{sorted(job['services'])!r} — the environment must be the compose stack"
    )
    for step in _steps(job):
        run = step.get("run")
        if not isinstance(run, str):
            continue
        tokens = shlex.split(run)
        assert "alembic" not in tokens and "vector" not in run, (
            f"step {step.get('name')!r} re-implements compose's migrate one-shot by hand: {run!r}"
        )


def test_python_ci_stack_up_steps_are_identical_to_harness_gates() -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise.
    harness-gate's browser-qa job is the canonical stack-up recipe (`docker compose up -d
    --build` + the health-wait loop). python-ci must carry the SAME `run:` text for both
    steps, in that order, before any test runs — two copies with nothing pinning them
    equal is exactly the drift this module exists to stop."""
    ci_steps = _steps(_test_and_typecheck())
    gate_steps = _steps(_job("harness-gate.yml", "browser-qa"))
    for name in STACK_UP_STEPS:
        ci_step = _step_named(ci_steps, name, "python-ci test-and-typecheck")
        gate_step = _step_named(gate_steps, name, "harness-gate browser-qa")
        assert ci_step.get("run") == gate_step.get("run"), (
            f"step {name!r} differs between python-ci and harness-gate:\n"
            f"python-ci:    {ci_step.get('run')!r}\nharness-gate: {gate_step.get('run')!r}"
        )
    names = [s.get("name") for s in ci_steps]
    up_index = names.index(STACK_UP_STEPS[0])
    wait_index = names.index(STACK_UP_STEPS[1])
    run_tests_index = names.index("Run tests")
    assert up_index < wait_index < run_tests_index, (
        f"stack must be up and healthy before tests run; step order is {names!r}"
    )


def test_python_ci_tears_the_stack_down_even_on_failure() -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise.
    `docker compose down -v` under `if: always()` — the same teardown harness-gate uses —
    so a red run does not leave volumes behind for a re-run on the same runner."""
    steps = _steps(_test_and_typecheck())
    teardown = [
        s for s in steps if isinstance(s.get("run"), str) and _run_tokens(s)[:4] == ["docker", "compose", "down", "-v"]
    ]
    assert len(teardown) == 1, (
        f"expected exactly one `docker compose down -v` step: {[s.get('name') or s.get('uses') for s in steps]!r}"
    )
    assert str(teardown[0].get("if", "")).strip() == "always()", (
        f"teardown step must run `if: always()`, got {teardown[0].get('if')!r}"
    )


# --- Playwright is available to the Python tests that drive it -----------------------------


def test_python_ci_sets_up_node_installs_the_e2e_suite_and_chromium() -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise.
    tests/invariants/test_e2e_environment_identity.py, test_postgres_port_resolution_parity.py
    and test_e2e_fixture_disposal.py spawn `npx playwright test`; without node, `e2e/`
    node_modules and a Chromium they SKIPPED-BLOCKING and the job's own assertion step
    fails. `npm ci` against the lockfile, not `npm install` — CI must install what the
    lockfile says, never resolve afresh."""
    steps = _steps(_test_and_typecheck())
    node_setups = _steps_using(steps, "actions/setup-node")
    assert len(node_setups) == 1, f"expected exactly one actions/setup-node step: {[s.get('uses') for s in steps]!r}"
    with_ = node_setups[0].get("with") or {}
    assert str(with_.get("node-version")) == E2E_NODE_VERSION, (
        f"e2e runs under Node {E2E_NODE_VERSION} in harness-gate; python-ci sets up {with_.get('node-version')!r}"
    )
    assert with_.get("cache-dependency-path") == "e2e/package-lock.json", with_

    npm_ci = [
        s
        for s in steps
        if isinstance(s.get("run"), str) and _run_tokens(s)[:2] == ["npm", "ci"] and s.get("working-directory") == "e2e"
    ]
    assert len(npm_ci) == 1, f"expected exactly one `npm ci` step with working-directory e2e: {steps!r}"

    chromium = [
        s
        for s in steps
        if isinstance(s.get("run"), str)
        and _run_tokens(s)[:3] == ["npx", "playwright", "install"]
        and "chromium" in _run_tokens(s)
        and "--with-deps" in _run_tokens(s)
        and s.get("working-directory") == "e2e"
    ]
    assert len(chromium) == 1, (
        f"expected exactly one `npx playwright install --with-deps chromium` step in e2e/: "
        f"{[s.get('name') or s.get('uses') for s in steps]!r}"
    )

    names = [s.get("name") or s.get("uses") for s in steps]
    assert names.index(npm_ci[0].get("name") or npm_ci[0].get("uses")) < names.index("Run tests")
    assert names.index(chromium[0].get("name") or chromium[0].get("uses")) < names.index("Run tests")


# --- the job cannot go green on a stack that never came up ---------------------------------


def test_python_ci_keeps_the_skipped_blocking_assertion_and_names_the_compose_database() -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise.
    The assertion step is what turns "compose Postgres unreachable, infra suite skipped"
    into a red job; `DATABASE_URL` must be the compose stack's published port on
    loopback (docker-compose.yml binds `127.0.0.1:${POSTGRES_PORT:-5432}`), set
    explicitly so a changed api/config.py default cannot silently repoint the job."""
    job = _test_and_typecheck()
    steps = _steps(job)
    run_tests = _step_named(steps, "Run tests", "python-ci test-and-typecheck")
    assertion = [
        s for s in steps if isinstance(s.get("run"), str) and "SKIPPED-BLOCKING" in s["run"] and s is not run_tests
    ]
    assert len(assertion) == 1, (
        f"expected exactly one step grepping the pytest log for SKIPPED-BLOCKING: "
        f"{[s.get('name') or s.get('uses') for s in steps]!r}"
    )
    names = [s.get("name") or s.get("uses") for s in steps]
    assert names.index("Run tests") < names.index(assertion[0].get("name") or assertion[0].get("uses"))

    env = job.get("env") or {}
    assert env.get("DATABASE_URL") == COMPOSE_DATABASE_URL, (
        f"DATABASE_URL must name the compose stack's Postgres on 127.0.0.1:5432, got {env.get('DATABASE_URL')!r}"
    )


# --- checkout: full history at the PR head, on every caller ---------------------------------


def test_every_caller_workflow_checks_out_full_history_at_the_pr_head() -> None:
    """structural-only: GitHub Actions checkout configuration has no local runtime to
    exercise. tests/harness/test_check_commit_anchors.py's real-ledger test resolves every
    commit sha the ledger names — on python-ci's shallow clone it reported
    `commits.unresolvable` on history that exists. The shape harness-check.yml already has
    (test_harness_check_workflow_parity.py pins it there) belongs on every job that runs
    the suite or reads the ledger."""
    for name in CALLER_WORKFLOWS:
        jobs = _load_workflow(name).get("jobs") or {}
        runner_jobs = {job_id: job for job_id, job in jobs.items() if isinstance(job, dict) and job.get("steps")}
        assert runner_jobs, f"{name} has no job with steps"
        for job_id, job in runner_jobs.items():
            checkouts = _steps_using(_steps(job), "actions/checkout")
            assert len(checkouts) == 1, f"{name}:{job_id} has {len(checkouts)} checkout steps"
            with_ = checkouts[0].get("with") or {}
            assert with_.get("fetch-depth") == 0, f"{name}:{job_id} checkout must set fetch-depth: 0, got with: {with_!r}"
            assert with_.get("ref") == PR_HEAD_REF, f"{name}:{job_id} checkout must set ref: {PR_HEAD_REF!r}, got with: {with_!r}"
