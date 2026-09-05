"""Run the three required gates for a task and write results into its YAML.

    python3 -m tools.harness.gate TASK-0001 [--dry-run]

Gates, per .harness/tasks/SCHEMA.yaml:
  developer_loop  - runnable here: `sys.executable -m pytest -q` +
                     `sys.executable -m mypy src tools/harness tests`
                     (tool-and-args kept identical to
                     .github/workflows/python-ci.yml — see
                     BACKEND_DEV_LOOP_COMMANDS; the interpreter itself is
                     bound directly to sys.executable, not the literal
                     `python3` CI names, per HAR-005 — see that constant's
                     comment), plus frontend lint/typecheck/test if
                     frontend/package.json exists. A SKIPPED-BLOCKING infra
                     test (compose Postgres unreachable) fails this gate
                     even though pytest exits 0 — an untested claim is not
                     a passing gate.
                     Fix 16 U10: for a `tier: cosmetic` task the loop is
                     LOCALIZED — typecheck + frontend lint/typecheck + only
                     the task's own risk-sidecar proofs whose path lies in
                     the task diff — and the block records
                     `scope: localized` so the ledger shows the narrower
                     run (see run_developer_loop / _localized_plan).
  agentic_loop    - NOT automatable by this script. A human or a reviewing
                    agent has to actually read the diff and judge it; this
                    script cannot fake that judgment. `review.py` is the sole
                    sanctioned writer of this gate — gate.py only READS the
                    existing recorded verdict (if any) to decide fail-closed
                    exit status; it never writes this key.
  browser_qa      - runs the Playwright suite in e2e/ if present. If e2e/
                    does not exist, recorded skipped with the reason, never
                    pass — an untested claim is not a passing gate.

This script never records `pass` for a gate it did not actually run.

Fail-closed: `main()` exits nonzero unless every required gate — including
the agentic_loop verdict already on disk, written by review.py — is a
GENUINE pass. "Genuine" is defined once, in tools/harness/_gate_provenance
(shared with check.py so the two tools cannot silently disagree about what
counts): every SCHEMA.yaml provenance field present, head_sha fresh
(current HEAD, or reached only through task-ledger-only commits),
tree_clean recorded true, and — for agentic_loop — a reviewer that differs
from the implementer, with diff_sha256 recomputed and matched, not merely
present. A hand-written `{status: pass, head_sha: HEAD}` with nothing else
is an assertion, not a pass, and is refused. `pending`/`skipped` are always
failures. `--dry-run` never writes anything for the fail-closed check to
evaluate and exits 0 — unless the task record itself cannot be loaded
(fix 03's duplicate-key refusal, exit 1): since fix 16 U10 the record is
read BEFORE gating, dry-run or not, because its `tier`/`commits`/`risk`
decide whether developer_loop is localized.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.database_identity import fetch_database_identity
from tools.harness import _gate_provenance
from tools.harness._cli_ids import non_blank_id
from tools.harness._hermetic_exec import interpreter_provenance
from tools.harness._proof_runner import (
    OUTCOME_FOR_REASON,
    SKIPPED_BLOCKING_MARKER,
    Outcome,
    ReasonCode,
    _proof_file,
    run_proof,
)
from tools.harness._store import load_yaml, write_text_atomic
from tools.harness._yaml import DuplicateKeyError, dump_roundtrip, load_roundtrip

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / ".harness" / "tasks"
EVIDENCE_LIMIT = 4000  # chars kept per gate; truncated evidence is still real output

# Gates gate.py itself is allowed to write. agentic_loop is deliberately
# excluded — review.py owns it (see module docstring).
_GATE_PY_OWNED_GATES = ("developer_loop", "browser_qa")

# The backend half of developer_loop, kept as one named constant instead of
# inlined so a single test (tests/harness/test_developer_loop_ci_parity.py)
# can assert it matches what .github/workflows/python-ci.yml actually runs.
# Two hand-maintained command lists that must agree is exactly how this
# drifted in the first place (R1): CI moved to `python3 -m pytest -q` +
# `python3 -m mypy src tools/harness tests` (374a2f5, to cover tools/harness
# and the tests/-scoped NewType guard) while gate.py stayed on bare
# `pytest -q` / `mypy src` — a strictly narrower check than CI's, so a
# developer could see local green on something CI would reject. A fully
# structural fix (the workflow deriving its command from this file, or vice
# versa) would mean gate.py either generating YAML or the workflow shelling
# out through Python for a single command line — more moving parts than the
# problem warrants for two lines. A test that fails the moment they diverge
# again is the right amount of structure: it can't silently drift twice.
#
# `-m X` rather than bare `X`: `-m` puts the cwd on sys.path first, which
# is what CI relies on and what the tool-and-args portion here must match.
# (Fix 15: tests/ now has a tests/__init__.py and pyproject.toml sets
# `pythonpath = ["."]`, either of which independently fixes the bare-
# `pytest`-can't-import-`tools.harness` failure this comment used to cite
# as the reason for `-m` — CI parity is the reason that survives; keeping
# `-m` here is still correct, just no longer load-bearing for that failure
# mode.)
#
# The interpreter is `sys.executable`, not the string "python3" — HAR-005.
# `python3` is PATH-resolved: it names a policy ("whichever interpreter the
# calling shell picks first"), not an interpreter, and the exact
# reproduction was a test importing mypy at runtime, passing under
# anaconda's `pytest` (mypy installed there) and failing under a
# framework-build `pytest` (mypy absent), both invoked identically. Only
# sys.executable — the interpreter THIS process is itself running under, the
# one `pip install -e '.[dev]'` populated — is genuinely bound. This is a
# constant a caller BUILDS, not a string someone recorded and this tool has
# to parse back apart to recover an interpreter from (that parsing problem
# is what tools/harness/_hermetic_exec.bind_to_interpreter solves for
# check.py's proof.command); there is no interpreter to lose here, so
# naming it directly is the whole fix — no adapter, no indirection through
# a shared rewriter for a problem this call site doesn't have.
#
# python-ci.yml necessarily still names the interpreter as the literal
# `python3` — a workflow file cannot reference sys.executable, since that
# path is only known once a Python process is already running. So the two
# lists are expected to differ in element 0 and agree on everything after
# it; test_developer_loop_ci_parity.py compares the tool-and-args portion,
# not the full list, for exactly this reason.
BACKEND_DEV_LOOP_COMMANDS: list[list[str]] = [
    [sys.executable, "-m", "pytest", "-q"],
    [sys.executable, "-m", "mypy", "src", "tools/harness", "tools/controlplane", "tests"],
]

# Substring `tests/api/conftest.py`'s `_skip_blocking` fixture writes into
# every skip message, and the exact string python-ci.yml's "Assert the infra
# suite actually ran" step greps `pytest -q`'s captured output for. Matching
# it here — rather than reimplementing skip detection some other way — is
# what makes the local gate and CI check the identical signal for "an infra
# claim went untested", not two independently-written guesses at it.
#
# Fix 05b §2: imported from _proof_runner (see its own definition), not
# redeclared here — two independent copies of the same literal can drift
# out of sync with no test catching it, which defeats the whole point of
# a shared marker gate.py and the proof runner must agree on byte-for-byte.


@dataclass
class GateResult:
    status: str  # pass | fail | skipped | pending
    evidence: str
    command: str = ""
    # What the database held before and after the run. Present for browser_qa;
    # empty for gates where it means nothing. A gate that records only "the
    # suite passed" cannot show what it passed AGAINST — see observe_conditions.
    conditions: dict[str, Any] = field(default_factory=dict)
    # Fix 05 (docs/harness-fixes/05-proof-runner-outcomes.md §5): SCHEMA.yaml's
    # `status` vocabulary is unchanged (pass|fail|skipped|pending) — BLOCKED
    # and ERROR both still map to `status: fail` for entailment purposes.
    # `reason_code` is what actually distinguishes a runner crash
    # (`runner_unavailable`/`runner_error`) or an infra-unreachable skip
    # (`infrastructure_unavailable`) from a genuine product failure
    # (`proof_failed`) — the worst (by ERROR > BLOCKED > FAIL > PASS) of the
    # per-command reason codes below. `None` only for `agentic_loop`/
    # `browser_qa` paths that don't run through this per-command loop.
    reason_code: str | None = None
    # Fix 18-A: set ONLY on a genuine browser_qa FAIL — the durable-copy
    # record {path, sha256_of_stdout, file_count} written by
    # _preserve_browser_qa_failure_artifacts. None on pass/skipped/pending,
    # and for every other gate (developer_loop, agentic_loop) — this field
    # means nothing there.
    evidence_artifacts: dict[str, Any] | None = None
    # Fix 16 U10: how wide developer_loop actually ran. `None` (the default,
    # and the only value for every other gate) means the full loop and is
    # written as NO key; `"localized"` (SCHEMA.yaml `vocabularies.gate_scope`)
    # is written onto the developer_loop block ONLY when a `tier: cosmetic`
    # task's loop genuinely ran narrower. Never hand-written.
    scope: str | None = None


# Fix 16 U10: the one tier value that narrows the gate. Compared EXACTLY —
# `Cosmetic` is `schema.tier` in check.py, and narrowing the gate on a
# declaration check.py rejects would be fail-open. Deliberately NOT
# check.py's `_effective_tier` (gate.py must not import the ledger reader —
# tests/harness/test_gate_does_not_read_the_ledger.py's layering rule).
COSMETIC_TIER = "cosmetic"
LOCALIZED_SCOPE = "localized"


@dataclass(frozen=True)
class _LocalizedPlan:
    """What a `tier: cosmetic` developer_loop will run instead of the full
    loop: the shell commands (typecheck + frontend lint/typecheck) and the
    proofs (`path[::nodeid]`, executed through `_proof_runner.run_proof`)
    whose file lies in the task diff. `diff_files` is kept for evidence."""

    commands: list[list[str]]
    proofs: list[str]
    diff_files: list[str]


def _task_diff_files(task: dict[str, Any], repo_root: Path) -> set[str] | None:
    """Files the task's recorded `commits:` change — fix 04's enumeration
    (`git diff-tree --root --diff-merges=first-parent` per commit, the same
    side of history check.py's `_commit_files` reads). `None` when the diff
    cannot be enumerated: no commits recorded, an entry that does not
    resolve to a commit, or a diff-tree failure. An absent diff is not
    evidence of an empty one — the caller must fall back to the FULL loop,
    never to "localized with nothing to run". List-form subprocess, never a
    shell string (a `commits:` token is ledger text, not trusted input)."""
    commits = task.get("commits")
    if not isinstance(commits, list) or not commits:
        return None
    files: set[str] = set()
    for entry in commits:
        parts = str(entry).split()
        if not parts:
            return None
        token = parts[0]
        rc, out = _run(["git", "rev-parse", "--verify", "--quiet", f"{token}^{{commit}}"], repo_root)
        if rc != 0 or not out.strip():
            return None
        sha = out.strip().splitlines()[0]
        rc, out = _run(
            [
                "git",
                "-c",
                "core.quotepath=off",
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "-r",
                "--root",
                "--diff-merges=first-parent",
                sha,
            ],
            repo_root,
        )
        if rc != 0:
            return None
        files.update(line for line in out.splitlines() if line)
    return files


class _SidecarUnloadable(Exception):
    """The task's `risk:` names a sidecar this tool cannot load faithfully
    (missing, unparseable, duplicate key, not a mapping)."""


def _sidecar_proofs(task: dict[str, Any], tasks_dir: Path) -> list[str]:
    """Every `proof:` string declared in the task's OWN risk sidecar
    (`.harness/tasks/TASK-NNNN.risk.yaml`, RISK-SCHEMA.yaml
    `surfaces[].evidence[].proof`), in declaration order, de-duplicated.

    The sidecar is part of the task's own record set (`.harness/tasks/
    TASK-NNNN.*`, the same boundary check.py's `_first_impl_commit` and
    `_gate_provenance`'s freshness rule draw) — it is the ONLY proof source
    gate.py may read: `.harness/learned/invariants/` is the ledger, and a
    gate whose outcome depends on ledger state is the deadlock
    test_gate_does_not_read_the_ledger.py documents.

    `risk:` absent, null, or the literal `retro` (SCHEMA.yaml: a task that
    predates risk.py) declares no proofs — `[]`, honestly. `risk:` naming a
    path that cannot be loaded raises `_SidecarUnloadable`: the claim
    "every declared proof touching the diff ran" is then unverifiable and
    the caller must not narrow the gate."""
    risk_ref = task.get("risk")
    if risk_ref in (None, "", "retro"):
        return []
    if not isinstance(risk_ref, str):
        raise _SidecarUnloadable(f"risk: {risk_ref!r} is not a sidecar path")
    sidecar = tasks_dir / risk_ref
    if not sidecar.exists():
        raise _SidecarUnloadable(f"{sidecar} does not exist")
    try:
        risk = load_yaml(sidecar)
    except (DuplicateKeyError, ValueError, OSError) as exc:
        raise _SidecarUnloadable(f"{sidecar}: {exc}") from exc
    proofs: list[str] = []
    surfaces = risk.get("surfaces")
    for surface in surfaces if isinstance(surfaces, list) else []:
        if not isinstance(surface, dict):
            continue
        evidence = surface.get("evidence")
        for row in evidence if isinstance(evidence, list) else []:
            if not isinstance(row, dict):
                continue
            proof = row.get("proof")
            if isinstance(proof, str) and proof.strip() and proof.strip() not in proofs:
                proofs.append(proof.strip())
    return proofs


def _localized_plan(
    task: dict[str, Any] | None, tasks_dir: Path, frontend_dir: Path
) -> tuple[_LocalizedPlan | None, str | None]:
    """(plan, reason_not_localized). `(None, None)` for a task that is not
    `tier: cosmetic` (or no task at all) — the full loop, silently. `(None,
    reason)` for a cosmetic task whose diff or sidecar cannot be trusted —
    the full loop, with the reason written into evidence so the ledger
    says why a cosmetic task got the wide gate. `(plan, None)` otherwise."""
    if not isinstance(task, dict) or task.get("tier") != COSMETIC_TIER:
        return None, None
    diff_files = _task_diff_files(task, REPO_ROOT)
    if diff_files is None:
        return None, (
            "task diff could not be enumerated from `commits:` (none recorded, or an entry "
            "does not resolve) — an absent diff is not an empty one"
        )
    try:
        declared = _sidecar_proofs(task, tasks_dir)
    except _SidecarUnloadable as exc:
        return None, f"risk sidecar could not be loaded ({exc}) — declared proofs are unverifiable"
    proofs = [proof for proof in declared if _proof_file(proof) in diff_files]
    commands: list[list[str]] = [cmd for cmd in BACKEND_DEV_LOOP_COMMANDS if "mypy" in cmd]
    if (frontend_dir / "package.json").exists():
        commands += [["npm", "run", "lint"], ["npm", "run", "typecheck"]]
    return _LocalizedPlan(commands=commands, proofs=proofs, diff_files=sorted(diff_files)), None


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run a command for real and return (returncode, combined output).

    `env`, when given, is the FULL environment for the subprocess (fix 11:
    `run_browser_qa` passes `{**os.environ, "E2E_RUN_ID": ...}` so the
    Playwright process it launches agrees with gate.py's own recorded run
    id) — `None` means "inherit this process's environment unchanged",
    `subprocess.run`'s own default."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=600,
            env=env,
        )
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    output = proc.stdout + proc.stderr
    return proc.returncode, output


def _truncate(text: str, limit: int = EVIDENCE_LIMIT) -> str:
    """Fix 18-A: keeps the FIRST `limit` chars AND the LAST `limit` chars,
    not just the first. A pytest/Playwright failure's actual summary and
    traceback live at the END of combined output — the original head-only
    truncation silently discarded exactly the part a human needs to
    diagnose a failure. Untruncated whenever the text already fits within
    2*limit (unchanged for anything short)."""
    if len(text) <= 2 * limit:
        return text
    dropped = len(text) - 2 * limit
    return (
        text[:limit]
        + f"\n... [truncated, {dropped} more chars — keeping the first {limit} and last {limit}] ...\n"
        + text[-limit:]
    )


def run_developer_loop(
    dry_run: bool, *, task: dict[str, Any] | None = None, tasks_dir: Path | None = None
) -> GateResult:
    """`task` is the loaded task record (fix 16 U10: its `tier`, `commits`
    and `risk` decide whether the loop is localized — see `_localized_plan`);
    `None` (the default, and every pre-U10 caller) always means the full
    loop. `tasks_dir` locates the task's risk sidecar (default: TASKS_DIR)."""
    frontend_dir = REPO_ROOT / "frontend"
    has_frontend = (frontend_dir / "package.json").exists()
    plan, not_localized_reason = _localized_plan(task, tasks_dir or TASKS_DIR, frontend_dir)

    proofs: list[str] = []
    scope: str | None = None
    preamble: list[str] = []
    if plan is not None:
        # Fix 16 U10: typecheck + lint + only the proofs whose path lies in
        # the task diff. The full suite is the tier's OWN definition of
        # "not required" (fix16 §3), and the ledger says so via `scope`.
        commands: list[list[str]] = list(plan.commands)
        proofs = list(plan.proofs)
        scope = LOCALIZED_SCOPE
        preamble.append(
            f"[scope] {LOCALIZED_SCOPE}: tier: {COSMETIC_TIER} — typecheck + lint + the "
            f"{len(proofs)} declared proof(s) whose path lies in the task diff "
            f"({len(plan.diff_files)} file(s): {', '.join(plan.diff_files)}). The full suite "
            "is not required for this tier (fix 16 §3)."
        )
    else:
        commands = list(BACKEND_DEV_LOOP_COMMANDS)
        if has_frontend:
            commands += [
                ["npm", "run", "lint"],
                ["npm", "run", "typecheck"],
                ["npm", "run", "test"],
            ]
        if not_localized_reason:
            preamble.append(
                f"[scope] not localized despite tier: {COSMETIC_TIER}: {not_localized_reason}. "
                "Running the FULL loop (fail-closed: wider, never narrower)."
            )

    command_desc = "; ".join([" ".join(cmd) for cmd in commands] + [f"proof {proof}" for proof in proofs])

    if dry_run:
        plan_lines = [
            " ".join(cmd) + (f"  (cwd={frontend_dir})" if cmd[0] == "npm" else "")
            for cmd in commands
        ] + [f"proof {proof}  (via _proof_runner.run_proof)" for proof in proofs]
        plan_text = "\n".join(preamble + ["[dry-run] would run:"] + plan_lines)
        return GateResult(status="pending", evidence=plan_text, command=command_desc, scope=scope)

    evidence_parts: list[str] = list(preamble)
    all_passed = True
    skipped_blocking = False
    command_reason_codes: list[str] = []
    for cmd in commands:
        cwd = frontend_dir if cmd[0] == "npm" else REPO_ROOT
        returncode, output = _run(cmd, cwd)
        passed = returncode == 0
        all_passed = all_passed and passed
        if SKIPPED_BLOCKING_MARKER in output:
            skipped_blocking = True
        # Fix 05: per-command reason code (#14 — a runner crash and a
        # product failure used to both surface as `fail` with no way to
        # tell them apart).
        if SKIPPED_BLOCKING_MARKER in output:
            command_reason_codes.append(ReasonCode.infrastructure_unavailable.value)
        elif returncode == 127:
            command_reason_codes.append(ReasonCode.runner_unavailable.value)
        elif returncode != 0:
            command_reason_codes.append(ReasonCode.proof_failed.value)
        else:
            command_reason_codes.append(ReasonCode.proof_passed.value)
        evidence_parts.append(
            f"$ {' '.join(cmd)} (cwd={cwd.relative_to(REPO_ROOT) or '.'})\n"
            f"exit={returncode}\n{_truncate(output)}"
        )
    for proof in proofs:
        # Fix 16 U10: proofs go through fix 05's single entry point, whose
        # ReasonCode IS the per-command reason code (no second
        # classification of the same output). `require_narrow=False`: a
        # whole-file proof is a legitimate declaration here, as in check.py.
        run = run_proof(proof, REPO_ROOT, require_narrow=False)
        passed = run.outcome is Outcome.PASS
        all_passed = all_passed and passed
        if run.reason is ReasonCode.infrastructure_unavailable or SKIPPED_BLOCKING_MARKER in run.output_tail:
            skipped_blocking = True
        command_reason_codes.append(run.reason.value)
        evidence_parts.append(
            f"$ proof {run.target} (runner={run.runner})\n"
            f"outcome={run.outcome.value} reason={run.reason.value} — {run.detail}\n{_truncate(run.output_tail)}"
        )
    # HAR-005 provenance: BACKEND_DEV_LOOP_COMMANDS is already bound to
    # sys.executable at the source (no separate binding step needed — see
    # that constant's comment), so this is unconditional, not "if a
    # rewrite happened" the way check.py's proof.command binding is. A
    # future reader must be able to tell whether a passing claim was made
    # under a different interpreter than theirs — the field that would
    # have let HAR-005 be diagnosed in seconds instead of five confused runs.
    evidence_parts.append(
        "interpreter: {interpreter} (python {python_version})".format(**interpreter_provenance())
    )
    if skipped_blocking:
        # An untested claim is not a passing gate — the same rule
        # `_gate_provenance` enforces for hand-forged provenance, one door
        # over. pytest exits 0 on a skipped test, so exit code alone would
        # read this as a pass; it isn't one. Deliberately `fail`, not a
        # distinct non-pass status: SCHEMA.yaml's gate_status vocabulary
        # doesn't have a "ran but something was unproven" state, and
        # inventing one here would let developer_loop go green by matching
        # a status check.py/gate.py don't fail-close on. `fail` is also the
        # actionable framing — the remedy (start the compose Postgres
        # stack, or export DATABASE_URL for a remapped local port) is a
        # real fix, not a state to route around.
        all_passed = False
        evidence_parts.append(
            f"{SKIPPED_BLOCKING_MARKER} detected in test output above — infra claims went "
            "unproven this run (compose Postgres unreachable). Not a pass: start the database "
            "(`docker compose up -d --build`, or export DATABASE_URL if it's remapped locally) "
            "and rerun."
        )
    status = "pass" if all_passed else "fail"
    return GateResult(
        status=status,
        evidence=_truncate("\n\n".join(evidence_parts), EVIDENCE_LIMIT * max(1, len(commands) + len(proofs))),
        command=command_desc,
        reason_code=_worst_reason_code(command_reason_codes),
        scope=scope,
    )


# Fix 05: ERROR > BLOCKED > FAIL > PASS, matching _proof_runner.Outcome's
# own ordering — the worst outcome across a gate's commands is what the
# gate block's own reason_code reports.
_OUTCOME_SEVERITY = {Outcome.ERROR: 3, Outcome.BLOCKED: 2, Outcome.FAIL: 1, Outcome.PASS: 0}


def _worst_reason_code(reason_codes: list[str]) -> str | None:
    if not reason_codes:
        return None
    worst = max(reason_codes, key=lambda code: _OUTCOME_SEVERITY[OUTCOME_FOR_REASON[ReasonCode(code)]])
    return worst


def run_agentic_loop(dry_run: bool) -> GateResult:
    note = (
        "agentic_loop cannot be certified by this script — it requires a "
        "human or reviewing agent to read the actual diff and judge it. "
        "Recorded pending; fill this in by hand after review."
    )
    if dry_run:
        return GateResult(status="pending", evidence=f"[dry-run] would record: {note}")
    return GateResult(status="pending", evidence=note)


# The browser gate always runs headed. Headless can pass on rendering, focus
# and visibility failures that only surface once a compositor is involved, and
# INV-QA-0001 exists because green automated gates are not evidence a
# user-facing outcome works — a browser gate that never shows a browser makes a
# weaker claim than it appears to. `--workers=1` is part of the same decision
# rather than a performance knob: headed workers open real windows that steal
# focus from one another, so parallelism becomes flake the moment the run is
# visible.
#
# On a headless Linux host (CI) this requires a virtual display; the workflow
# wraps the same invocation in `xvfb-run`. See .github/workflows/harness-gate.yml.
HEADED_ARGS = ["--headed", "--workers=1"]


def _project_is_database_backed() -> bool:
    """True when this project actually has a database whose state is worth
    recording — i.e. a compose file declaring a postgres service.

    The conditions requirement is scoped to projects that HAVE conditions.
    A repository with no database (including the throwaway repos
    tests/harness/test_gate_fail_closed.py builds) has no row counts to
    record, and demanding them there would be refusing evidence that cannot
    exist rather than evidence that was not gathered.
    """
    compose = REPO_ROOT / "docker-compose.yml"
    if not compose.exists():
        return False
    try:
        return "postgres" in compose.read_text(encoding="utf-8")
    except OSError:
        return False


def observe_conditions(database_url: str | None = None) -> dict[str, Any]:
    """What the database held at this moment: a row count per table.

    Exists because a gate that records only "the suite passed" cannot show what
    it passed AGAINST. Two defects this session lived exactly there — a
    pagination bug that only appears past one page of rows, proven against a
    freshly pruned two-row table; and a fixture leak that grew the table every
    run while every gate recorded a pass.

    Tables are enumerated from the database, never from a list kept here. A
    Phase 2 table (sources, versions, jobs, chunks, embeddings) is therefore
    covered the day it is created rather than the day someone remembers to add
    it — the same enumerate-from-reality rule tests/invariants/ uses.

    An unreachable database reports `available: False` WITH a reason. It must
    never come back as an empty reading: a silent zero makes "nothing leaked"
    and "nothing was measured" identical in the ledger, which is the ambiguity
    this was written to remove.

    Fix 08: the DSN itself is resolved through `Settings`, the one place
    precedence (constructor arg -> env -> repo-root .env -> compose defaults)
    lives — `database_url` here IS that constructor-arg override (level 1);
    absent that, `Settings()` resolves levels 2-4 on its own. No second
    `POSTGRES_PORT`/`.env` reader exists in this file any more.
    """
    settings = Settings(database_url=database_url) if database_url else Settings()
    # database_url is Optional only so Settings' own fallback validator can
    # fill it (see config.py's _fill_database_url); by construction time it
    # is always a str.
    assert settings.database_url is not None, "Settings().database_url unset after validation"
    dsn: str = settings.database_url
    fingerprint = settings.database_fingerprint

    try:
        import asyncio

        import asyncpg
    except ImportError as exc:  # pragma: no cover - asyncpg is a project dep
        return {"available": False, "reason": f"asyncpg unavailable: {exc}", "row_counts": {}}

    async def _read() -> dict[str, int]:
        connection = await asyncpg.connect(dsn, timeout=5)
        try:
            tables = await connection.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
            )
            counts: dict[str, int] = {}
            for row in tables:
                name = row["tablename"]
                # Identifier comes from pg_tables, not from user input; quoted
                # anyway so an unusual table name cannot break the statement.
                counts[name] = int(await connection.fetchval(f'SELECT count(*) FROM "{name}"'))
            return counts
        finally:
            await connection.close()

    try:
        counts = asyncio.run(_read())
    except Exception as exc:
        return {
            "available": False,
            "reason": f"could not read row counts from {_redact(dsn)}: {exc.__class__.__name__}: {exc}",
            "row_counts": {},
            "fingerprint": fingerprint,
        }

    return {"available": True, "dsn": _redact(dsn), "row_counts": counts, "fingerprint": fingerprint}


def _redact(dsn: str) -> str:
    """DSNs carry a password. Evidence blocks are committed."""
    return re.sub(r"//[^@]*@", "//***@", dsn)


def _describe_conditions(before: dict[str, Any], after: dict[str, Any]) -> str:
    """Human-readable summary appended to the gate's evidence, so the numbers
    are legible without parsing YAML."""
    if not before.get("available") or not after.get("available"):
        reason = before.get("reason") or after.get("reason") or "unknown"
        return f"[conditions] UNAVAILABLE — {reason}. This gate cannot show what it ran against."

    before_counts = before.get("row_counts") or {}
    after_counts = after.get("row_counts") or {}
    changed = {
        table: (before_counts.get(table, 0), after_counts.get(table, 0))
        for table in sorted(set(before_counts) | set(after_counts))
        if before_counts.get(table, 0) != after_counts.get(table, 0)
    }
    lines = [
        "[conditions] row counts before -> after",
        f"  tables observed: {len(after_counts)}",
    ]
    if changed:
        lines.append("  CHANGED BY THIS RUN (a suite that owns its fixtures leaves these equal):")
        lines.extend(f"    {table}: {b} -> {a}" for table, (b, a) in changed.items())
    else:
        lines.append("  unchanged by this run — the suite disposed of everything it created")
    return "\n".join(lines)


def _e2e_run_id() -> str:
    """Fix 11 (docs/harness-fixes/11-browser-state-ownership.md): the id
    that names this run's agent namespace (`e2e-<run_id>-*`). An explicit
    `E2E_RUN_ID` always wins (lets a developer re-run against a namespace
    they already know); otherwise 8 lowercase hex characters, matching
    `e2e/fixtures.ts`'s own fallback so a bare `npx playwright test` (no
    gate) still gets a well-formed namespace."""
    explicit = os.environ.get("E2E_RUN_ID")
    if explicit:
        return explicit
    return secrets.token_hex(4)


async def _resolve_database_identity(dsn: str) -> str | None:
    """The SAME query + hash `PostgresIdentityProvider.identity()`
    (`api/routes/health.py`) runs, computed once here so gate.py hands the
    Playwright subprocess an identity it does not need to re-derive.
    Returns `None` (never a fallback value) when the connection or query
    fails — `E2E_DATABASE_IDENTITY` is then simply absent from the
    subprocess env, and the suite's own preflight (which independently
    computes its own identity against whatever DSN it resolves) is what
    actually refuses the run; this function's job is only to hand over a
    value when one is genuinely available, never to paper over one that
    is not."""
    try:
        import asyncpg
    except ImportError:  # pragma: no cover - asyncpg is a project dep
        return None
    try:
        connection = await asyncpg.connect(dsn, timeout=5)
    except Exception:
        return None
    try:
        return await fetch_database_identity(connection)
    except Exception:
        return None
    finally:
        await connection.close()


def _preserve_browser_qa_failure_artifacts(
    task_id: str, run_id: str, stdout_text: str, e2e_dir: Path
) -> dict[str, Any]:
    """Fix 18-A: `browser_qa.evidence` truncates to EVIDENCE_LIMIT chars
    each side (see `_truncate`), and `e2e/test-results/` (Playwright
    traces, retain-on-failure) is silently overwritten by the very next
    run — so a one-off failure (TASK-0007 this session: a spec failed in
    322ms) leaves nothing anyone can diagnose after the fact.

    Copies the FULL, untruncated stdout+stderr and the entire
    `test-results/` tree into a durable, gitignored
    `.harness/evidence/<task_id>-<run_id>/` directory (see root
    `.gitignore`'s `.harness/evidence/` entry — untracked so `tree_clean`
    never reads false because of it). Called ONLY on a genuine FAIL
    (`run_browser_qa` gates the call on `status == "fail"`); a PASS copies
    nothing — doubling disk usage on the common case buys nothing a
    passing gate already proves.

    `REPO_ROOT` is read as the module global at call time (not bound at
    import), the same pattern every other REPO_ROOT-relative path in this
    file uses — tests that `monkeypatch.setattr(gate, "REPO_ROOT", ...)`
    redirect this too."""
    dest = REPO_ROOT / ".harness" / "evidence" / f"{task_id}-{run_id}"
    dest.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest / "stdout.txt", stdout_text)

    test_results_src = e2e_dir / "test-results"
    if test_results_src.is_dir():
        shutil.copytree(test_results_src, dest / "test-results", dirs_exist_ok=True)

    file_count = sum(1 for p in dest.rglob("*") if p.is_file())
    return {
        "path": str(dest.relative_to(REPO_ROOT)),
        "sha256_of_stdout": hashlib.sha256(stdout_text.encode("utf-8")).hexdigest(),
        "file_count": file_count,
    }


def run_browser_qa(dry_run: bool, task_id: str | None = None) -> GateResult:
    e2e_dir = REPO_ROOT / "e2e"
    if not e2e_dir.exists():
        reason = f"e2e/ does not exist at {e2e_dir}; no Playwright suite to run."
        return GateResult(status="skipped", evidence=reason)

    run_id = _e2e_run_id()
    api_base_url = os.environ.get("E2E_API_BASE_URL", "http://localhost:8000")
    # Fix P2-033 (TASK-0006): resolve the database ONCE, through Settings —
    # the one authoritative resolver — and hand the Playwright subprocess
    # the resolved DSN and its instance identity EXPLICITLY, rather than
    # letting the subprocess re-derive both from ambient os.environ with
    # its own (TypeScript-side) precedence rules. See
    # .harness/tasks/TASK-0006.analysis.yaml `why`.
    settings = Settings()
    assert settings.database_url is not None, "Settings().database_url unset after validation"
    resolved_dsn = settings.database_url
    # gate.py sets E2E_RUN_ID explicitly (never lets the Playwright process
    # invent its own) so the namespace fixtures.ts names agents with and the
    # run id recorded in conditions below always agree. E2E_DATABASE_URL is
    # the same idea applied to the database itself (level 1 of fixtures.ts's
    # precedence — always wins for a gate-launched run).
    subprocess_env: dict[str, str] = {**os.environ, "E2E_RUN_ID": run_id, "E2E_DATABASE_URL": resolved_dsn}
    resolved_identity: str | None = None
    if not dry_run:
        import asyncio

        resolved_identity = asyncio.run(_resolve_database_identity(resolved_dsn))
        if resolved_identity is not None:
            subprocess_env["E2E_DATABASE_IDENTITY"] = resolved_identity

    npx = shutil.which("npx")
    base = ["npx", "playwright", "test"] if npx else ["playwright", "test"]
    cmd = base + HEADED_ARGS
    command_desc = " ".join(cmd) + f" (cwd={e2e_dir}, E2E_RUN_ID={run_id})"
    if dry_run:
        return GateResult(
            status="pending",
            evidence=f"[dry-run] would run: {' '.join(cmd)} (cwd={e2e_dir}, E2E_RUN_ID={run_id})",
            command=command_desc,
        )

    before = observe_conditions()
    returncode, output = _run(cmd, e2e_dir, env=subprocess_env)
    after = observe_conditions()

    status = "pass" if returncode == 0 else "fail"
    evidence = _truncate(output) + "\n\n" + _describe_conditions(before, after)
    evidence_artifacts: dict[str, Any] | None = None
    if status == "fail" and task_id:
        evidence_artifacts = _preserve_browser_qa_failure_artifacts(task_id, run_id, output, e2e_dir)
    return GateResult(
        status=status,
        evidence=evidence,
        command=command_desc,
        evidence_artifacts=evidence_artifacts,
        conditions={
            "before": before,
            "after": after,
            "run_id": run_id,
            "api_base_url": api_base_url,
            # TASK-0006 (P2-033): the identity gate.py itself resolved and
            # handed the Playwright subprocess via E2E_DATABASE_IDENTITY —
            # None when it could not be computed (unreachable/refused
            # query), never a fallback guess. Non-secret by construction
            # (database_identity.py), safe in a committed evidence block.
            "database_identity": resolved_identity,
        },
    )


def _current_head_sha(cwd: Path) -> str | None:
    """Return the repo's current HEAD sha, or None if `cwd` isn't a git repo
    (or git isn't available). Callers must treat None as "can't verify" and
    fail closed, not as a green light."""
    returncode, output = _run(["git", "rev-parse", "HEAD"], cwd)
    return output.strip() if returncode == 0 else None


def run_gates_for_task(
    task_id: str, dry_run: bool = False, *, tasks_dir: Path | None = None
) -> dict[str, GateResult]:
    """`tasks_dir` overrides the module-level `TASKS_DIR` (default: this
    repo's `.harness/tasks`) — needed so `main()`'s `--harness-dir` can
    point the task-record LOAD/WRITE at a temp harness for testing. The
    dev/agentic/browser-qa gates themselves still run against THIS repo's
    actual code (REPO_ROOT) regardless — a fixture harness relocates the
    LEDGER, not the codebase being gated."""
    # Fix 16 U10: the task's OWN record (tier / commits / risk) decides
    # whether developer_loop is localized. Read only if it exists — a
    # missing record keeps its existing failure mode (FileNotFoundError
    # from _write_results, non-dry-run only) and gates the full loop.
    task_path = (tasks_dir or TASKS_DIR) / f"{task_id}.yaml"
    task: dict[str, Any] | None = load_yaml(task_path) if task_path.exists() else None
    results = {
        "developer_loop": run_developer_loop(dry_run, task=task, tasks_dir=tasks_dir or TASKS_DIR),
        "agentic_loop": run_agentic_loop(dry_run),
        "browser_qa": run_browser_qa(dry_run, task_id=task_id),
    }
    if not dry_run:
        _write_results(task_id, results, tasks_dir=tasks_dir)
    return results


def _write_results(task_id: str, results: dict[str, GateResult], *, tasks_dir: Path | None = None) -> None:
    """Write gate.py-owned gates (developer_loop, browser_qa) with full
    provenance. agentic_loop is deliberately NEVER written here — review.py
    is its sole sanctioned writer (SCHEMA.yaml, M2). Whatever is already on
    disk for agentic_loop (a real verdict, or still `pending`) is left
    untouched, so gate.py can never clobber a review that already ran, and
    can never manufacture one that didn't."""
    tasks_dir = tasks_dir or TASKS_DIR
    task_path = tasks_dir / f"{task_id}.yaml"
    if not task_path.exists():
        raise FileNotFoundError(f"no task file at {task_path}")
    # Fix 07 §2: load_roundtrip (not load_yaml) — this task's OWNED keys
    # (gates.developer_loop, gates.browser_qa, updated_at) are mutated in
    # place on the loaded CommentedMap below, and dumped back with
    # dump_roundtrip, so every comment/blank-line/quote-style on every
    # OTHER key (title, predicted_files, gates.agentic_loop, ...) survives
    # this write byte-for-byte. load_roundtrip raises the same normalised
    # DuplicateKeyError load_yaml did — main()'s refuse-path is unchanged.
    task = load_roundtrip(task_path)
    now = datetime.now(timezone.utc).isoformat()
    head_sha = _current_head_sha(REPO_ROOT)
    # ignore_path: this task's OWN ledger record may already carry an
    # uncommitted edit from review.py (agentic_loop, written earlier in the
    # same session) — that must not read as dirty. Any other uncommitted
    # change, including a tracked file a test command actually modified,
    # still does. See _gate_provenance.tree_is_clean's docstring — this is
    # the fix for the tree_clean sibling of the head_sha ancestry bug.
    try:
        ledger_relpath = str(task_path.relative_to(REPO_ROOT))
    except ValueError:
        # tasks_dir points outside REPO_ROOT (a fixture harness in a temp
        # dir) — tree_is_clean's ignore_path only makes sense relative to
        # the repo git status is read against, so there's nothing to
        # ignore-exempt in that case; the tree_clean check below still
        # runs, just without that one exemption.
        ledger_relpath = None
    tree_clean = _gate_provenance.tree_is_clean(REPO_ROOT, ignore_path=ledger_relpath)
    implementer = task.get("agent")
    for gate_name in _GATE_PY_OWNED_GATES:
        result = results[gate_name]

        # A browser_qa pass that cannot say what it ran against is downgraded,
        # not accepted. The suite passing tells you the software works under
        # SOME condition; without the row counts, nobody can tell whether that
        # condition resembled production or an empty table — which is exactly
        # how a pagination defect and a fixture leak both passed this gate
        # repeatedly (see tests/harness/test_browser_qa_records_conditions.py).
        status = result.status
        condition_note = ""
        if gate_name == "browser_qa" and status == "pass" and _project_is_database_backed():
            before = (result.conditions or {}).get("before") or {}
            after = (result.conditions or {}).get("after") or {}
            if not (before.get("available") and after.get("available")):
                status = "fail"
                condition_note = (
                    "\n\n[gate] DOWNGRADED pass -> fail: the suite passed but the database "
                    "conditions could not be observed, so this gate cannot show what it ran "
                    "against. Point DATABASE_URL (or POSTGRES_PORT) at the compose Postgres "
                    "and re-run. An unobserved condition is not a passing one."
                )

        evidence = result.evidence + condition_note
        task["gates"][gate_name] = {
            "status": status,
            "base_sha": head_sha,
            "head_sha": head_sha,
            "tree_clean": tree_clean,
            "command": result.command,
            "evidence": evidence,
            "evidence_digest": hashlib.sha256(evidence.encode("utf-8")).hexdigest(),
            "conditions": result.conditions or None,
            "reviewer": None,
            "implementer": implementer,
            "ran_at": now,
        }
        if gate_name == "browser_qa" and result.evidence_artifacts:
            # Fix 18-A: present ONLY when a FAIL actually preserved
            # artifacts — omitted entirely (never written as null) on a
            # pass, matching SCHEMA.yaml's own "omit until it runs"
            # convention for optional blocks like `reconciliation`.
            task["gates"][gate_name]["evidence_artifacts"] = result.evidence_artifacts
        if gate_name == "developer_loop":
            # Fix 15: SCHEMA.yaml declares reason_code on developer_loop
            # ONLY (the WORST of run_developer_loop's per-command
            # ReasonCodes) — it was computed correctly on GateResult but
            # silently dropped here, so a reader could never tell a runner
            # crash from a product failure from the written ledger alone.
            # Scoped to this gate, not written onto browser_qa at all
            # (run_browser_qa never sets GateResult.reason_code, so writing
            # an always-None key there would just be schema noise for a
            # field the schema doesn't put on that block).
            task["gates"][gate_name]["reason_code"] = result.reason_code
            if result.scope is not None:
                # Fix 16 U10: `scope` is written ONLY when the loop actually
                # ran narrower (SCHEMA.yaml: absent means full; never
                # hand-written). A full run writes no key — not `full`, not
                # null — so a pre-U10 block and a full-scope block read the
                # same.
                task["gates"][gate_name]["scope"] = result.scope
    task["updated_at"] = now
    dump_roundtrip(task_path, task)


def _required_gates_pass_fresh(task_id: str, *, tasks_dir: Path | None = None) -> tuple[bool, str]:
    """Fail-closed evaluation of a task's recorded gates against the ledger
    on disk (post-write). Every one of the three required gates must be a
    GENUINE pass per `_gate_provenance.gate_is_valid_pass` — the single
    definition shared with check.py, so a gate cannot be "pass enough" for
    one tool and not the other. `pending`/`skipped`, a gate missing any
    provenance field, a stale head_sha, or (for agentic_loop) a
    self-reviewed or diff_sha256-mismatched verdict all fail this check.
    Returns (ok, human-readable reason)."""
    tasks_dir = tasks_dir or TASKS_DIR
    task_path = tasks_dir / f"{task_id}.yaml"
    task = load_yaml(task_path)
    current_head = _gate_provenance.current_head_sha(REPO_ROOT)
    reasons: list[str] = []
    for gate_name in _gate_provenance.REQUIRED_GATES:
        gate = task.get("gates", {}).get(gate_name) or {}
        ok, reason = _gate_provenance.gate_is_valid_pass(gate_name, gate, current_head, REPO_ROOT)
        if not ok:
            reasons.append(f"{gate_name}: {reason}")
    return (not reasons), "; ".join(reasons)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", type=non_blank_id, help="e.g. TASK-0001")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would run without running it or writing the task file",
    )
    parser.add_argument(
        "--harness-dir",
        type=Path,
        default=None,
        help="Path to a .harness directory (default: this repo's .harness). "
        "Exists so tests can point the task-record load/write at a fixture "
        "tree; the gates themselves still run against this repo's own code.",
    )
    args = parser.parse_args(argv)
    tasks_dir = (args.harness_dir / "tasks") if args.harness_dir else None

    try:
        results = run_gates_for_task(args.task_id, dry_run=args.dry_run, tasks_dir=tasks_dir)
    except DuplicateKeyError as exc:
        # Fix 03 §5: a tool must never write into a record it could not
        # load faithfully.
        print(f"refuse: {exc.path}:{exc.line}: key {exc.key!r} repeated", file=sys.stderr)
        return 1

    for gate_name, result in results.items():
        print(f"[{gate_name}] {result.status}")
        print(result.evidence)
        print()

    if args.dry_run:
        return 0

    ok, reason = _required_gates_pass_fresh(args.task_id, tasks_dir=tasks_dir)
    if not ok:
        print(f"GATE FAILED (fail-closed): {reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
