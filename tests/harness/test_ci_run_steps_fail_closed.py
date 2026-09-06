"""CI wave 2 [CI-F] — every `run:` step in every workflow fails CLOSED: a
non-zero exit anywhere in the step's last pipeline turns the step red.

History this pins (probe run 33979657237, python-ci on the owner's repo): the
`Run tests` step `python3 -m pytest -q 2>&1 | tee /tmp/pytest-output.log`
reported SUCCESS while pytest printed `1 failed, 2744 passed`. A `run:` step
with no `shell:` key executes under `bash -e {0}` — no `pipefail` — so the
pipeline's status is `tee`'s. GitHub's workflow-syntax reference,
`defaults.run.shell` table (fetched 2026-09-05):

  unspecified | "The default shell on non-Windows platforms. Note that this
                runs a different command to when `bash` is specified
                explicitly." | `bash -e {0}`
  bash        | `bash --noprofile --norc -eo pipefail {0}`

and on defaults precedence: "When more than one default setting is defined
with the same name, GitHub uses the most specific default setting" — per
setting NAME, so a job-level `working-directory` does not displace a
workflow-level `shell`.

The class is "any `run:` whose last command is a pipeline, in any workflow,
under the unspecified shell". The fix makes the class impossible rather than
patching the one instance: every workflow declares `defaults.run.shell: bash`
at the top level, which switches every step to the explicit-`bash` command
line above (pipefail on). What this module holds together, read from the
workflow files:

- every job that has `steps:` runs under an effective `shell: bash` (job-level
  `defaults.run.shell` or workflow-level `defaults.run.shell`);
- no `run:` step's last command line is a pipeline unless that effective shell
  is bash or the step itself sets `pipefail` / reads `PIPESTATUS`;
- none of the gating jobs — python-ci test-and-typecheck, frontend-ci
  lint-typecheck-build, harness-gate browser-qa — is `continue-on-error` at
  the job level or on any step (closes CI-A review's coverage-gap note;
  harness-check.yml's job is already pinned by test_harness_check_workflow_
  parity.py);
- the SKIPPED-BLOCKING assertion step's `run:` text is pinned verbatim.

Behavioural siblings (fix 12 pairing): the two GitHub shell command lines
are executed locally against `false | tee`, proving the unspecified shell
returns 0 and the explicit-bash one returns non-zero — the mechanism the
structural tests exist to enforce; the pinned assertion text is executed
against a log with and without the marker; and the detectors are driven over
scratch workflow-shaped YAML in both the offending and the fixed shape.
"""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
ALL_WORKFLOWS = ("python-ci.yml", "frontend-ci.yml", "harness-gate.yml", "harness-check.yml")

# (workflow, job) pairs whose red/green IS the CI verdict. harness-check.yml's
# own job is pinned by test_harness_check_workflow_parity.py already.
GATING_JOBS = (
    ("python-ci.yml", "test-and-typecheck"),
    ("frontend-ci.yml", "lint-typecheck-build"),
    ("harness-gate.yml", "browser-qa"),
)

# The exact command GitHub runs for each shell setting (workflow-syntax
# reference, defaults.run.shell table). `{0}` is the step's script file.
UNSPECIFIED_SHELL_ARGV = ["bash", "-e"]
EXPLICIT_BASH_ARGV = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]

SKIPPED_BLOCKING_ASSERTION_STEP = "Assert the infra suite actually ran (not a silent skip)"
SKIPPED_BLOCKING_ASSERTION_RUN = (
    'if grep -q "SKIPPED-BLOCKING" /tmp/pytest-output.log; then\n'
    '  echo "::error::an infra-backed test skipped in CI — the compose stack was not reachable, '
    'so this run does not demonstrate the infra claims it exists to prove." >&2\n'
    "  exit 1\n"
    "fi\n"
)


# --- detectors (pure functions over parsed workflow mappings) --------------------------------


def _load_workflow(name: str) -> dict[Any, Any]:
    """Keys are `Any`, not `str`: PyYAML (YAML 1.1) reads the bare key `on`
    as the boolean True."""
    loaded = yaml.safe_load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{name} did not parse to a mapping"
    return loaded


def _runner_jobs(workflow: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    """Jobs that run steps on a runner — a `uses:` job (reusable-workflow call)
    has no steps and no shell of its own."""
    jobs = workflow.get("jobs") or {}
    return {job_id: job for job_id, job in jobs.items() if isinstance(job, dict) and job.get("steps")}


def _defaults_shell(scope: dict[Any, Any]) -> str | None:
    defaults = scope.get("defaults")
    if not isinstance(defaults, dict):
        return None
    run = defaults.get("run")
    if not isinstance(run, dict):
        return None
    shell = run.get("shell")
    return str(shell) if shell is not None else None


def effective_shell(workflow: dict[Any, Any], job: dict[str, Any], step: dict[str, Any]) -> str | None:
    """Most specific `shell` setting wins: step, then job defaults, then workflow defaults."""
    step_shell = step.get("shell")
    if step_shell is not None:
        return str(step_shell)
    return _defaults_shell(job) or _defaults_shell(workflow)


def _last_command_line(run: str) -> str:
    lines = [line.strip() for line in run.strip().splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    return lines[-1] if lines else ""


def _ends_in_pipeline(run: str) -> bool:
    """`|` as its own token — `||` is a list operator, not a pipe, and a `|`
    inside quotes is data. shlex's punctuation_chars mode splits operators
    out of adjacent words so `a|b` and `a | b` both read as a pipe."""
    lexer = shlex.shlex(_last_command_line(run), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return "|" in _last_command_line(run)
    return "|" in tokens


def _step_opts_out_of_fail_open(run: str) -> bool:
    return "pipefail" in run or "PIPESTATUS" in run


def jobs_without_explicit_bash(workflow: dict[Any, Any]) -> list[str]:
    """Runner jobs whose effective default shell is not `bash`."""
    return [
        job_id
        for job_id, job in _runner_jobs(workflow).items()
        if (_defaults_shell(job) or _defaults_shell(workflow)) != "bash"
    ]


def fail_open_pipe_steps(workflow: dict[Any, Any]) -> list[str]:
    """`"<job>/<step name>"` for every run step whose last command is a
    pipeline under a shell that does not set pipefail and does not opt out
    itself."""
    offenders: list[str] = []
    for job_id, job in _runner_jobs(workflow).items():
        for step in job["steps"]:
            if not isinstance(step, dict) or not isinstance(step.get("run"), str):
                continue
            run: str = step["run"]
            if not _ends_in_pipeline(run):
                continue
            if effective_shell(workflow, job, step) == "bash" or _step_opts_out_of_fail_open(run):
                continue
            offenders.append(f"{job_id}/{step.get('name') or step.get('uses') or '<unnamed>'}")
    return offenders


def continue_on_error_sites(workflow: dict[Any, Any], job_id: str) -> list[str]:
    """Job-level and step-level `continue-on-error` keys, whatever their value —
    even `false` is a knob nobody should be reaching for on a gating job."""
    job = (workflow.get("jobs") or {}).get(job_id)
    assert isinstance(job, dict), f"no job {job_id!r}"
    sites: list[str] = []
    if "continue-on-error" in job:
        sites.append(f"{job_id} (job level)")
    for index, step in enumerate(job.get("steps") or []):
        if isinstance(step, dict) and "continue-on-error" in step:
            sites.append(f"{job_id}/step[{index}] {step.get('name') or step.get('uses') or '<unnamed>'}")
    return sites


# --- the real workflows --------------------------------------------------------------------


@pytest.mark.parametrize("workflow_name", ALL_WORKFLOWS)
def test_every_workflow_job_declares_bash_shell_so_pipefail_is_on(workflow_name: str) -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise
    (test_bash_without_pipefail_returns_tees_exit_status runs the two shell command lines
    the setting selects between). Every runner job must resolve to `shell: bash` via
    `defaults.run.shell` — the one setting that switches GitHub from `bash -e {0}` to
    `bash --noprofile --norc -eo pipefail {0}` for every step in the job at once."""
    workflow = _load_workflow(workflow_name)
    assert _runner_jobs(workflow), f"{workflow_name} has no job with steps"
    offenders = jobs_without_explicit_bash(workflow)
    assert offenders == [], (
        f"{workflow_name}: jobs {offenders!r} run under the unspecified shell (`bash -e {{0}}`, no pipefail) — "
        "declare `defaults: run: shell: bash` at the workflow level (or on the job)"
    )


@pytest.mark.parametrize("workflow_name", ALL_WORKFLOWS)
def test_no_run_step_ends_in_a_pipe_without_pipefail(workflow_name: str) -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise
    (see test_bash_without_pipefail_returns_tees_exit_status for the mechanism). This is
    the exact shape that went green on a failed pytest: a step whose last command is a
    pipeline, under a shell whose status is the pipeline's LAST command."""
    offenders = fail_open_pipe_steps(_load_workflow(workflow_name))
    assert offenders == [], (
        f"{workflow_name}: steps {offenders!r} end in a pipeline under a shell without pipefail — the step's "
        "exit status is the last command's (probe run 33979657237: `pytest | tee` reported SUCCESS on `1 failed`)"
    )


@pytest.mark.parametrize(("workflow_name", "job_id"), GATING_JOBS)
def test_no_gating_job_or_step_is_continue_on_error(workflow_name: str, job_id: str) -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise
    (test_continue_on_error_detector_flags_job_and_step_level drives the detector over
    scratch YAML). A `continue-on-error` anywhere on a gating job is the other way a
    red step becomes a green job — the shape harness-check.yml's Report step had for
    months (test_harness_check_workflow_parity.py's history)."""
    sites = continue_on_error_sites(_load_workflow(workflow_name), job_id)
    assert sites == [], f"{workflow_name}:{job_id} carries continue-on-error at {sites!r}"


def test_skipped_blocking_assertion_run_text_is_pinned() -> None:
    """structural-only: GitHub Actions configuration has no local runtime to exercise
    (test_skipped_blocking_assertion_text_exits_nonzero_only_when_marker_present runs
    the pinned text). The step is what turns "infra suite skipped" into a red job; its
    `run:` is pinned verbatim so a softened grep, a dropped `exit 1` or a renamed log
    path cannot slip through as a wording tweak."""
    job = _runner_jobs(_load_workflow("python-ci.yml"))["test-and-typecheck"]
    matching = [s for s in job["steps"] if isinstance(s, dict) and s.get("name") == SKIPPED_BLOCKING_ASSERTION_STEP]
    assert len(matching) == 1, f"expected exactly one step named {SKIPPED_BLOCKING_ASSERTION_STEP!r}, got {len(matching)}"
    assert matching[0].get("run") == SKIPPED_BLOCKING_ASSERTION_RUN, (
        f"the SKIPPED-BLOCKING assertion step's run text drifted:\n{matching[0].get('run')!r}"
    )
    assert "continue-on-error" not in matching[0]


# --- behavioural siblings ----------------------------------------------------------------------


def _bash_status(argv_prefix: list[str], script: Path) -> int:
    return subprocess.run([*argv_prefix, str(script)], capture_output=True, text=True, timeout=30).returncode


def test_bash_without_pipefail_returns_tees_exit_status(tmp_path: Path) -> None:
    """The mechanism itself, run locally: the `bash -e {0}` command line GitHub uses for
    an unspecified shell reports 0 for `false | tee`, and the `bash --noprofile --norc
    -eo pipefail {0}` line it uses for `shell: bash` reports non-zero — which is why the
    structural tests above demand `shell: bash` rather than trusting a green step."""
    script = tmp_path / "step.sh"
    script.write_text("false | tee /dev/null\n", encoding="utf-8")
    assert _bash_status(UNSPECIFIED_SHELL_ARGV, script) == 0, (
        "premise broken: `bash -e` no longer returns tee's status for `false | tee` — re-read GitHub's shell table"
    )
    assert _bash_status(EXPLICIT_BASH_ARGV, script) != 0, (
        "`bash --noprofile --norc -eo pipefail` returned 0 for `false | tee` — pipefail is not doing its job"
    )


def test_skipped_blocking_assertion_text_exits_nonzero_only_when_marker_present(tmp_path: Path) -> None:
    """Runs the pinned assertion text under the explicit-bash command line with the log
    path redirected into tmp_path: a log carrying SKIPPED-BLOCKING must exit 1, a clean
    log must exit 0 — the pinned text has to be the thing it claims, not just stable."""
    log = tmp_path / "pytest-output.log"
    script = tmp_path / "assert.sh"
    script.write_text(SKIPPED_BLOCKING_ASSERTION_RUN.replace("/tmp/pytest-output.log", str(log)), encoding="utf-8")

    log.write_text("2744 passed\nSKIPPED-BLOCKING: compose Postgres unavailable\n", encoding="utf-8")
    assert _bash_status(EXPLICIT_BASH_ARGV, script) == 1

    log.write_text("2745 passed\n", encoding="utf-8")
    assert _bash_status(EXPLICIT_BASH_ARGV, script) == 0


_SCRATCH_WORKFLOW = """
name: scratch
on: push
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Health
        run: |
          status=$(docker inspect x 2>/dev/null || echo "starting")
          echo "$status"
      - name: Tests
        run: python3 -m pytest -q 2>&1 | tee /tmp/out.log
      - name: Quoted pipe is data
        run: echo "a | b"
  call-only:
    uses: ./.github/workflows/other.yml
"""


def test_pipefail_detector_flags_the_probe_shape_and_accepts_each_fix() -> None:
    """Scratch workflow-shaped YAML in the exact probe shape (`pytest | tee`, no shell):
    the detector names that step and nothing else — `||` and a quoted `|` are not
    pipes, a `uses:` job has no shell to check. Each accepted fix then clears it:
    workflow-level `defaults.run.shell: bash`, job-level, step-level `shell: bash`,
    and `set -o pipefail` / `${PIPESTATUS[0]}` in the step itself."""
    workflow = yaml.safe_load(_SCRATCH_WORKFLOW)
    assert fail_open_pipe_steps(workflow) == ["build/Tests"]
    assert jobs_without_explicit_bash(workflow) == ["build"]

    fixed = yaml.safe_load(_SCRATCH_WORKFLOW)
    fixed["defaults"] = {"run": {"shell": "bash"}}
    assert fail_open_pipe_steps(fixed) == []
    assert jobs_without_explicit_bash(fixed) == []

    job_level = yaml.safe_load(_SCRATCH_WORKFLOW)
    job_level["jobs"]["build"]["defaults"] = {"run": {"working-directory": "frontend", "shell": "bash"}}
    assert fail_open_pipe_steps(job_level) == []
    assert jobs_without_explicit_bash(job_level) == []

    step_level = yaml.safe_load(_SCRATCH_WORKFLOW)
    step_level["jobs"]["build"]["steps"][1]["shell"] = "bash"
    assert fail_open_pipe_steps(step_level) == []
    assert jobs_without_explicit_bash(step_level) == ["build"], "a step-level shell does not cover the job"

    for opt_out in ("set -o pipefail\npython3 -m pytest -q 2>&1 | tee /tmp/out.log", "python3 -m pytest -q | tee /tmp/out.log; exit ${PIPESTATUS[0]}"):
        opted = yaml.safe_load(_SCRATCH_WORKFLOW)
        opted["jobs"]["build"]["steps"][1]["run"] = opt_out
        assert fail_open_pipe_steps(opted) == []

    other_shell = yaml.safe_load(_SCRATCH_WORKFLOW)
    other_shell["defaults"] = {"run": {"shell": "sh"}}
    assert fail_open_pipe_steps(other_shell) == ["build/Tests"], "`sh -e` has no pipefail either"
    assert jobs_without_explicit_bash(other_shell) == ["build"]


def test_continue_on_error_detector_flags_job_and_step_level() -> None:
    """The detector reports a job-level knob, a step-level knob, and — because the
    knob's presence is the smell, not its value — `continue-on-error: false` too."""
    clean = yaml.safe_load(_SCRATCH_WORKFLOW)
    assert continue_on_error_sites(clean, "build") == []

    at_job = yaml.safe_load(_SCRATCH_WORKFLOW)
    at_job["jobs"]["build"]["continue-on-error"] = True
    assert continue_on_error_sites(at_job, "build") == ["build (job level)"]

    at_step = yaml.safe_load(_SCRATCH_WORKFLOW)
    at_step["jobs"]["build"]["steps"][1]["continue-on-error"] = False
    assert continue_on_error_sites(at_step, "build") == ["build/step[1] Tests"]
