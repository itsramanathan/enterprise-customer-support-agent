"""One proof-runner outcome model for every proof execution in the harness
(fix 05, docs/harness-fixes/05-proof-runner-outcomes.md). Closes D4 and
review points #6/#9/#14 together: `risk.py verify`, `check.py`'s proof
liveness, and `gate.py`'s developer_loop used to each reduce a runner's
real output to a bare bool, independently — three different ways to lose
the same information (was this a product failure, a broken import, an
unreachable dependency, or a runner that never ran at all?).

`run_proof` is the single entry point. It classifies every execution into
one of four `Outcome`s, each backed by a specific `ReasonCode` (the
mapping is fixed — see `OUTCOME_FOR_REASON` — and tested exhaustively):

- `PASS`    — the target ran, collected >=1 test, all passed, none skipped.
- `FAIL`    — the target ran and produced real evidence AGAINST the claim:
              an assertion failed, a test was skipped (not evidence), or a
              require_narrow proof covers more than one test.
- `BLOCKED` — the target could not be judged because of something outside
              itself: infrastructure unavailable, or a DIFFERENT file in
              the suite broke collection (D4 — Playwright/Vitest report 0
              tests for the WHOLE suite when ANY spec fails to import).
- `ERROR`   — the harness itself could not execute the target: the runner
              binary is missing, it crashed/timed out, the proof file is
              missing, THIS file failed to import, or the target collected
              zero tests for a reason that isn't a neighbour's fault.

`BLOCKED` and `ERROR` are never a pass and are never reported as a product
failure — the caller (risk.py/check.py/gate.py) must not fold either into
"the claim is false."
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

Runner = Literal["pytest", "vitest", "browser"]

# Same marker tests/api/conftest.py's `_skip_blocking` fixture writes into a
# skip reason, and python-ci.yml greps `pytest -q`'s output for — an infra
# claim going unproven, not a product failure. Defined here (not imported
# from gate.py) so gate.py can import it FROM this module without a cycle.
SKIPPED_BLOCKING_MARKER = "SKIPPED-BLOCKING"


class Outcome(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"
    ERROR = "error"


class ReasonCode(str, Enum):
    proof_passed = "proof_passed"
    proof_failed = "proof_failed"  # ran, assertions failed
    proof_skipped = "proof_skipped"  # ran, >=1 skipped (fails closed)
    proof_not_collected = "proof_not_collected"  # target collected 0 tests
    proof_import_failed = "proof_import_failed"  # THIS file failed to import
    unrelated_suite_import_failed = "unrelated_suite_import_failed"  # suite-level collection broke elsewhere
    proof_too_broad = "proof_too_broad"  # whole-file proof over a multi-test file
    runner_unavailable = "runner_unavailable"  # npx/pytest/vitest not found
    runner_error = "runner_error"  # runner exited abnormally, timeout, config
    infrastructure_unavailable = "infrastructure_unavailable"  # SKIPPED-BLOCKING marker / DB unreachable
    proof_file_missing = "proof_file_missing"


# The single fixed outcome<->reason mapping. Tested exhaustively in
# tests/harness/test_proof_runner.py: every ReasonCode appears exactly
# once, and the module never constructs a ProofRun outside this table.
OUTCOME_FOR_REASON: dict[ReasonCode, Outcome] = {
    ReasonCode.proof_passed: Outcome.PASS,
    ReasonCode.proof_failed: Outcome.FAIL,
    ReasonCode.proof_skipped: Outcome.FAIL,
    ReasonCode.proof_too_broad: Outcome.FAIL,
    ReasonCode.infrastructure_unavailable: Outcome.BLOCKED,
    ReasonCode.unrelated_suite_import_failed: Outcome.BLOCKED,
    ReasonCode.runner_unavailable: Outcome.ERROR,
    ReasonCode.runner_error: Outcome.ERROR,
    ReasonCode.proof_import_failed: Outcome.ERROR,
    ReasonCode.proof_not_collected: Outcome.ERROR,
    ReasonCode.proof_file_missing: Outcome.ERROR,
}


@dataclass(frozen=True)
class ProofRun:
    outcome: Outcome
    reason: ReasonCode
    runner: Runner
    target: str  # exactly what was executed (file, nodeid, grep)
    collected: int | None
    passed: int | None
    skipped: int | None
    output_tail: str  # last N lines
    detail: str  # one human sentence


def _make(reason: ReasonCode, runner: Runner, target: str, *, collected=None, passed=None, skipped=None, output_tail="", detail="") -> ProofRun:
    return ProofRun(
        outcome=OUTCOME_FOR_REASON[reason],
        reason=reason,
        runner=runner,
        target=target,
        collected=collected,
        passed=passed,
        skipped=skipped,
        output_tail=output_tail,
        detail=detail,
    )


# --- shell -------------------------------------------------------------------


def _run(cmd: list[str], cwd: Path, timeout: int = 600) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}"
    except subprocess.TimeoutExpired as exc:
        return 124, f"timed out after {timeout}s running {' '.join(cmd)}: {exc}"
    return proc.returncode, proc.stdout + proc.stderr


def _tail(output: str, n: int = 40) -> str:
    return "\n".join(output.splitlines()[-n:])


def _is_command_not_found(rc: int, out: str) -> bool:
    return rc == 127 or "command not found" in out.lower() or "not found" in out.lower() and "npx" in out.lower()


# --- targeting / dispatch ------------------------------------------------------


def _proof_file(proof: str) -> str:
    """A proof is `path::nodeid` or a bare path; return just the path part."""
    return proof.split("::", 1)[0]


def _proof_nodeid(proof: str) -> str | None:
    return proof.split("::", 1)[1] if "::" in proof else None


def proof_kind_for(proof: str) -> Runner:
    """Which runner can execute this proof — decided by WHERE the file
    lives, not by the claim's declared `kind:` (see risk.py's
    `kind_matches_proof`, the second-layer check that those two agree).
    Moved here from risk.py (fix 05) so `_proof_runner.py` can classify
    without importing risk.py, which now imports `run_proof` FROM here —
    risk.py re-exports this name so existing callers/tests are unaffected."""
    path = _proof_file(proof)
    if path.startswith("e2e/"):
        return "browser"
    if path.startswith("frontend/") and path.endswith((".test.ts", ".test.tsx")):
        return "vitest"
    if path.endswith((".ts", ".tsx", ".js", ".mjs")):
        return "browser"
    return "pytest"


def _escape_grep(text: str) -> str:
    """Escapes a test title for use as a `--grep`/`-t` regex argument —
    Playwright's `--grep` and Vitest's `-t` both match by regex, and a
    title containing regex metacharacters (`(`, `)`, `.`, `[`, etc. — real
    titles in this repo have parentheses) must be matched LITERALLY."""
    return re.escape(text)


def run_proof(proof: str, repo_root: Path, *, require_narrow: bool = True) -> ProofRun:
    """The single entry point every consumer routes through.

    `proof` is `path` or `path::nodeid`/`path::title` (pytest nodeid,
    Vitest/Playwright test title — dispatch to `-t`/`--grep` respectively).
    `require_narrow=True` (risk.py verify's default) rejects a whole-file
    proof over a file collecting more than one test as `proof_too_broad`;
    `require_narrow=False` (check.py proof liveness's default — an
    invariant's proof IS a whole universal file by design) accepts it."""
    runner = proof_kind_for(proof)
    path = _proof_file(proof)
    nodeid = _proof_nodeid(proof)
    target = proof

    if not (repo_root / path).exists():
        return _make(ReasonCode.proof_file_missing, runner, target, detail=f"{path} does not exist")

    if runner == "pytest":
        return _run_pytest(path, nodeid, repo_root, require_narrow, target)
    if runner == "vitest":
        return _run_vitest(path, nodeid, repo_root, require_narrow, target)
    return _run_browser(path, nodeid, repo_root, require_narrow, target)


# --- shared post-run classification --------------------------------------


_SKIPPED_COUNT_RE = re.compile(r"(\d+)\s+skipped", re.IGNORECASE)


def _classify_run_text(run_rc: int, run_out: str) -> tuple[ReasonCode, str, int]:
    """Text-based (pytest/Playwright) pass/fail/skip/blocked classification,
    shared so the SKIPPED-BLOCKING-vs-ordinary-skip distinction is made
    identically for both. Returns (reason, detail, skipped_count)."""
    skip_match = _SKIPPED_COUNT_RE.search(run_out)
    skipped_n = int(skip_match.group(1)) if skip_match else 0
    blocking = SKIPPED_BLOCKING_MARKER in run_out

    if run_rc != 0:
        if blocking:
            return ReasonCode.infrastructure_unavailable, "SKIPPED-BLOCKING: an infra claim went unproven, not a product failure", skipped_n
        return ReasonCode.proof_failed, "proof did not pass at HEAD", skipped_n
    if skipped_n > 0:
        if blocking:
            return (
                ReasonCode.infrastructure_unavailable,
                f"{skipped_n} SKIPPED-BLOCKING test(s) — infra unavailable, not a product failure",
                skipped_n,
            )
        return ReasonCode.proof_skipped, f"{skipped_n} skipped test(s) — not evidence, fails closed", skipped_n
    return ReasonCode.proof_passed, "passed", skipped_n


# --- pytest --------------------------------------------------------------------

PYTEST_COLLECTED_RE = re.compile(r"(\d+)\s+tests?\s+collected")
_PYTEST_PASSED_RE = re.compile(r"(\d+)\s+passed", re.IGNORECASE)
_PYTEST_TEST_ID_RE = re.compile(r"^(\S+::\S+)$", re.MULTILINE)


def _pytest_collect_ids(path: str, repo_root: Path) -> list[str]:
    rc, out = _run([sys.executable, "-m", "pytest", "--collect-only", "-q", path], repo_root)
    return _PYTEST_TEST_ID_RE.findall(out)


def _run_pytest(path: str, nodeid: str | None, repo_root: Path, require_narrow: bool, target: str) -> ProofRun:
    proof_arg = f"{path}::{nodeid}" if nodeid else path
    collect_cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", proof_arg]
    rc, out = _run(collect_cmd, repo_root)
    if _is_command_not_found(rc, out):
        return _make(ReasonCode.runner_unavailable, "pytest", target, output_tail=_tail(out), detail="pytest (sys.executable -m pytest) not found")
    if rc == 124:
        return _make(ReasonCode.runner_error, "pytest", target, output_tail=_tail(out), detail="pytest collection timed out")

    match = PYTEST_COLLECTED_RE.search(out)
    collected = int(match.group(1)) if match else 0

    if rc != 0 and collected == 0:
        # Pytest, given a specific target, only tries to collect FROM that
        # target — it doesn't have the whole-suite-reports-0 problem
        # Playwright/Vitest do (D4). A collection error at this point is
        # this file's own import failure (or a conftest.py it depends on).
        return _make(
            ReasonCode.proof_import_failed,
            "pytest",
            target,
            collected=0,
            output_tail=_tail(out),
            detail=f"{path} failed to import/collect",
        )
    if collected == 0:
        return _make(ReasonCode.proof_not_collected, "pytest", target, collected=0, output_tail=_tail(out), detail="target collected 0 tests")

    if require_narrow and nodeid is None and collected > 1:
        ids = _pytest_collect_ids(path, repo_root)[:3]
        return _make(
            ReasonCode.proof_too_broad,
            "pytest",
            target,
            collected=collected,
            output_tail=_tail(out),
            detail=f"{collected} tests collected in {path} — narrow to one, e.g. {ids}",
        )

    # Built directly with sys.executable (HAR-005) — there's no string to
    # recover an interpreter FROM here (this command is built by this
    # module, not parsed from someone else's proof.command), so no rewriter
    # is needed, the same reasoning gate.py's own dev-loop commands use.
    run_rc, run_out = _run([sys.executable, "-m", "pytest", "-q", proof_arg], repo_root)
    reason, detail, skipped_n = _classify_run_text(run_rc, run_out)
    passed_m = _PYTEST_PASSED_RE.search(run_out)
    passed_n = int(passed_m.group(1)) if passed_m else (collected if reason == ReasonCode.proof_passed else None)
    return _make(reason, "pytest", target, collected=collected, passed=passed_n, skipped=skipped_n, output_tail=_tail(run_out), detail=detail)


# --- vitest --------------------------------------------------------------------


def _parse_json_tail(out: str) -> dict | None:
    """Vitest's `--reporter=json` writes ONE JSON object to stdout,
    possibly surrounded by non-JSON warning lines (before) or a trailing
    `SKIPPED-BLOCKING` marker line this module itself appends in tests
    (after) — `raw_decode` parses just the object at each candidate `{`
    without requiring the rest of the string to also be valid JSON, unlike
    a bare `json.loads`."""
    decoder = json.JSONDecoder()
    idx = out.find("{")
    while idx != -1:
        try:
            obj, _end = decoder.raw_decode(out, idx)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        idx = out.find("{", idx + 1)
    return None


def _run_vitest(path: str, nodeid: str | None, repo_root: Path, require_narrow: bool, target: str) -> ProofRun:
    frontend_root = repo_root / "frontend"
    rel = path[len("frontend/"):] if path.startswith("frontend/") else path

    cmd = ["npx", "vitest", "run", rel, "--reporter=json"]
    if nodeid:
        cmd += ["-t", _escape_grep(nodeid)]
    rc, out = _run(cmd, frontend_root)
    if _is_command_not_found(rc, out):
        return _make(ReasonCode.runner_unavailable, "vitest", target, output_tail=_tail(out), detail="npx/vitest not found")
    if rc == 124:
        return _make(ReasonCode.runner_error, "vitest", target, output_tail=_tail(out), detail="vitest timed out")

    data = _parse_json_tail(out)
    if data is None:
        return _make(ReasonCode.runner_error, "vitest", target, output_tail=_tail(out), detail="vitest produced no parseable JSON output")

    total = data.get("numTotalTests", 0)
    if total == 0:
        # D4: distinguish "this file's own import broke" from "a DIFFERENT
        # spec elsewhere in the suite broke collection" by checking whether
        # the whole suite also collects 0.
        suite_rc, suite_out = _run(["npx", "vitest", "run", "--reporter=json"], frontend_root)
        suite_data = _parse_json_tail(suite_out)
        suite_total = (suite_data or {}).get("numTotalTests", 0)
        if suite_total > 0:
            return _make(ReasonCode.proof_not_collected, "vitest", target, collected=0, output_tail=_tail(out), detail="target collected 0 tests")
        if rel in out or Path(rel).name in out:
            return _make(
                ReasonCode.proof_import_failed, "vitest", target, collected=0, output_tail=_tail(out), detail=f"{rel} failed to import"
            )
        return _make(
            ReasonCode.unrelated_suite_import_failed,
            "vitest",
            target,
            collected=0,
            output_tail=_tail(suite_out),
            detail="a different spec file failed to import elsewhere in the suite",
        )

    assertions = [a for tr in data.get("testResults", []) for a in tr.get("assertionResults", [])]
    # `-t "<title>"` does not FILTER Vitest's collection — every test in the
    # file still runs, but non-matching ones report status "skipped". The
    # TARGETED collected count is therefore the non-skipped subset when a
    # nodeid was given.
    targeted = [a for a in assertions if not nodeid or a.get("status") != "skipped"]
    collected = len(targeted)
    if collected == 0:
        return _make(ReasonCode.proof_not_collected, "vitest", target, collected=0, output_tail=_tail(out), detail="target collected 0 tests")

    if require_narrow and nodeid is None and collected > 1:
        ids = [a.get("fullName") or a.get("title") for a in assertions[:3]]
        return _make(
            ReasonCode.proof_too_broad,
            "vitest",
            target,
            collected=collected,
            output_tail=_tail(out),
            detail=f"{collected} tests collected in {rel} — narrow to one, e.g. {ids}",
        )

    passed_n = sum(1 for a in targeted if a.get("status") == "passed")
    failed_n = sum(1 for a in targeted if a.get("status") == "failed")
    skipped_n = sum(1 for a in targeted if a.get("status") in ("skipped", "pending", "todo"))
    blocking = SKIPPED_BLOCKING_MARKER in out

    if failed_n > 0 or rc != 0:
        if blocking:
            reason, detail = ReasonCode.infrastructure_unavailable, "SKIPPED-BLOCKING: an infra claim went unproven, not a product failure"
        else:
            reason, detail = ReasonCode.proof_failed, "proof did not pass at HEAD"
    elif skipped_n > 0:
        if blocking:
            reason, detail = ReasonCode.infrastructure_unavailable, f"{skipped_n} SKIPPED-BLOCKING test(s) — infra unavailable"
        else:
            reason, detail = ReasonCode.proof_skipped, f"{skipped_n} skipped test(s) — not evidence, fails closed"
    else:
        reason, detail = ReasonCode.proof_passed, "passed"

    return _make(reason, "vitest", target, collected=collected, passed=passed_n, skipped=skipped_n, output_tail=_tail(out), detail=detail)


# --- browser (playwright) -------------------------------------------------------

PLAYWRIGHT_TOTAL_RE = re.compile(r"Total:\s*(\d+)\s+tests?")
_PLAYWRIGHT_TITLE_RE = re.compile(r"^\s*[✓✘·-]?\s*\d*[:\.\)]?\s*(.+?)\s*$", re.MULTILINE)


def _playwright_titles(list_out: str) -> list[str]:
    lines = [line.strip() for line in list_out.splitlines() if line.strip()]
    # Playwright's --list output lines look like "  [chromium] > file.spec.ts:12:5 > describe > title"
    titles = []
    for line in lines:
        if ">" in line:
            titles.append(line.rsplit(">", 1)[-1].strip())
    return titles


def _run_browser(path: str, nodeid: str | None, repo_root: Path, require_narrow: bool, target: str) -> ProofRun:
    e2e_root = repo_root / "e2e"
    rel = path[len("e2e/"):] if path.startswith("e2e/") else path
    grep_args = ["--grep", _escape_grep(nodeid)] if nodeid else []

    list_cmd = ["npx", "playwright", "test", "--list", rel, *grep_args]
    rc, out = _run(list_cmd, e2e_root)
    if _is_command_not_found(rc, out):
        return _make(ReasonCode.runner_unavailable, "browser", target, output_tail=_tail(out), detail="npx/playwright not found")
    if rc == 124:
        return _make(ReasonCode.runner_error, "browser", target, output_tail=_tail(out), detail="playwright --list timed out")

    match = PLAYWRIGHT_TOTAL_RE.search(out)
    collected = int(match.group(1)) if match else 0

    if collected == 0:
        # D4: `--list <file>` reports 0 for the WHOLE suite when ANY spec
        # fails to import — check the whole suite to tell "this proof is
        # broken" from "a neighbour is broken."
        suite_rc, suite_out = _run(["npx", "playwright", "test", "--list"], e2e_root)
        suite_match = PLAYWRIGHT_TOTAL_RE.search(suite_out)
        suite_collected = int(suite_match.group(1)) if suite_match else 0
        if suite_collected > 0:
            return _make(ReasonCode.proof_not_collected, "browser", target, collected=0, output_tail=_tail(out), detail="target collected 0 tests")
        if rel in suite_out or Path(rel).name in suite_out:
            return _make(
                ReasonCode.proof_import_failed, "browser", target, collected=0, output_tail=_tail(suite_out), detail=f"{rel} failed to import"
            )
        return _make(
            ReasonCode.unrelated_suite_import_failed,
            "browser",
            target,
            collected=0,
            output_tail=_tail(suite_out),
            detail="a different spec file failed to import elsewhere in the suite",
        )

    if require_narrow and nodeid is None and collected > 1:
        ids = _playwright_titles(out)[:3]
        return _make(
            ReasonCode.proof_too_broad,
            "browser",
            target,
            collected=collected,
            output_tail=_tail(out),
            detail=f"{collected} tests collected in {rel} — narrow to one, e.g. {ids}",
        )

    run_cmd = ["npx", "playwright", "test", rel, *grep_args]
    run_rc, run_out = _run(run_cmd, e2e_root)
    reason, detail, skipped_n = _classify_run_text(run_rc, run_out)
    passed_n = collected if reason == ReasonCode.proof_passed else None
    return _make(reason, "browser", target, collected=collected, passed=passed_n, skipped=skipped_n, output_tail=_tail(run_out), detail=detail)
