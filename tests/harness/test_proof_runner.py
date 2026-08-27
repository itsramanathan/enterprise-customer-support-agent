"""Fix 05 (docs/harness-fixes/05-proof-runner-outcomes.md) — the single
proof-runner outcome model. Every case is driven by monkeypatching
`tools.harness._proof_runner._run` with canned `(returncode, output)`
pairs, returned in call order (collect, then run — and, for vitest/
browser, a whole-suite collect fallback when the target collects zero).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools.harness import _proof_runner as pr


def _patch_run_sequence(monkeypatch, responses: list[tuple[int, str]]):
    calls: list[list] = []
    it = iter(responses)

    def fake_run(cmd, cwd, timeout=600):
        calls.append(cmd)
        try:
            return next(it)
        except StopIteration:
            return 1, "no more canned responses"

    monkeypatch.setattr(pr, "_run", fake_run)
    return calls


def _touch(tmp_path: Path, rel: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")


# --- outcome<->reason mapping exhaustiveness ---------------------------------


def test_every_reason_code_has_exactly_one_outcome_mapping() -> None:
    for reason in pr.ReasonCode:
        assert reason in pr.OUTCOME_FOR_REASON, f"{reason} missing from OUTCOME_FOR_REASON"
    assert len(pr.OUTCOME_FOR_REASON) == len(list(pr.ReasonCode))


def test_pass_only_maps_from_proof_passed() -> None:
    pass_reasons = [r for r, o in pr.OUTCOME_FOR_REASON.items() if o == pr.Outcome.PASS]
    assert pass_reasons == [pr.ReasonCode.proof_passed]


def test_fail_maps_from_exactly_failed_skipped_too_broad() -> None:
    fail_reasons = {r for r, o in pr.OUTCOME_FOR_REASON.items() if o == pr.Outcome.FAIL}
    assert fail_reasons == {pr.ReasonCode.proof_failed, pr.ReasonCode.proof_skipped, pr.ReasonCode.proof_too_broad}


def test_blocked_maps_from_exactly_infra_and_unrelated_suite() -> None:
    blocked_reasons = {r for r, o in pr.OUTCOME_FOR_REASON.items() if o == pr.Outcome.BLOCKED}
    assert blocked_reasons == {pr.ReasonCode.infrastructure_unavailable, pr.ReasonCode.unrelated_suite_import_failed}


def test_error_maps_from_exactly_runner_and_import_and_collect_reasons() -> None:
    error_reasons = {r for r, o in pr.OUTCOME_FOR_REASON.items() if o == pr.Outcome.ERROR}
    assert error_reasons == {
        pr.ReasonCode.runner_unavailable,
        pr.ReasonCode.runner_error,
        pr.ReasonCode.proof_import_failed,
        pr.ReasonCode.proof_not_collected,
        pr.ReasonCode.proof_file_missing,
    }


# --- proof_file_missing (runner-agnostic) ------------------------------------


def test_proof_file_missing(tmp_path: Path) -> None:
    result = pr.run_proof("tests/does_not_exist.py::test_x", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_file_missing


# --- title escaping for --grep/-t --------------------------------------------


def test_escape_grep_escapes_regex_metacharacters() -> None:
    escaped = pr._escape_grep("says Live: (vN) for a published agent")
    import re

    # A literal match of the original string, run through the escaped
    # pattern, must succeed — proving the escape preserves literal intent
    # rather than letting `(`/`)` act as regex grouping.
    assert re.search(escaped, "says Live: (vN) for a published agent")
    assert "\\(" in escaped and "\\)" in escaped


# --- pytest -------------------------------------------------------------------


def test_pytest_proof_passed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(
        monkeypatch,
        [
            (0, "1 test collected"),
            (0, "1 passed in 0.01s"),
        ],
    )
    result = pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert result.outcome == pr.Outcome.PASS
    assert result.reason == pr.ReasonCode.proof_passed
    assert result.runner == "pytest"


def test_pytest_proof_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(0, "1 test collected"), (1, "1 failed in 0.01s")])
    result = pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_failed


def test_pytest_proof_skipped(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(0, "1 test collected"), (0, "1 skipped in 0.01s")])
    result = pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_skipped


def test_pytest_proof_not_collected(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(0, "0 tests collected")])
    result = pr.run_proof("tests/test_x.py::test_missing", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_not_collected


def test_pytest_proof_import_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(2, "ERRORS\ntests/test_x.py:1: in <module>\nImportError: no module named foo")])
    result = pr.run_proof("tests/test_x.py", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_import_failed


def test_pytest_too_broad(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(0, "5 tests collected"), (0, "tests/test_x.py::test_a\ntests/test_x.py::test_b\n")])
    result = pr.run_proof("tests/test_x.py", tmp_path, require_narrow=True)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_too_broad
    assert result.collected == 5


def test_pytest_narrow_ok_when_require_narrow_false(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(0, "5 tests collected"), (0, "5 passed in 0.01s")])
    result = pr.run_proof("tests/test_x.py", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.PASS


def test_pytest_runner_unavailable(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(127, "command not found: pytest")])
    result = pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.runner_unavailable


def test_pytest_runner_error_timeout(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(monkeypatch, [(124, "timed out after 600s")])
    result = pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.runner_error


def test_pytest_infrastructure_unavailable(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    _patch_run_sequence(
        monkeypatch,
        [
            (0, "1 test collected"),
            (0, "1 skipped in 0.01s\nSKIPPED-BLOCKING: compose Postgres unavailable"),
        ],
    )
    result = pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert result.outcome == pr.Outcome.BLOCKED
    assert result.reason == pr.ReasonCode.infrastructure_unavailable


# --- vitest -------------------------------------------------------------------


_VITEST_PASS_JSON = '{"numTotalTests": 1, "testResults": [{"assertionResults": [{"title": "t", "fullName": "t", "status": "passed"}]}]}'
_VITEST_FAIL_JSON = '{"numTotalTests": 1, "testResults": [{"assertionResults": [{"title": "t", "fullName": "t", "status": "failed"}]}]}'
_VITEST_SKIP_JSON = '{"numTotalTests": 1, "testResults": [{"assertionResults": [{"title": "t", "fullName": "t", "status": "skipped"}]}]}'
_VITEST_BROAD_JSON = (
    '{"numTotalTests": 2, "testResults": [{"assertionResults": '
    '[{"title": "a", "fullName": "a", "status": "passed"}, {"title": "b", "fullName": "b", "status": "passed"}]}]}'
)
_VITEST_EMPTY_JSON = '{"numTotalTests": 0, "testResults": []}'


def test_vitest_proof_passed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(0, _VITEST_PASS_JSON)])
    result = pr.run_proof("frontend/src/x.test.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.PASS
    assert result.runner == "vitest"


def test_vitest_proof_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(1, _VITEST_FAIL_JSON)])
    result = pr.run_proof("frontend/src/x.test.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_failed


def test_vitest_proof_skipped(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(0, _VITEST_SKIP_JSON)])
    result = pr.run_proof("frontend/src/x.test.ts", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_skipped


def test_vitest_proof_not_collected(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(1, _VITEST_EMPTY_JSON), (0, _VITEST_PASS_JSON)])
    result = pr.run_proof("frontend/src/x.test.ts::nonexistent_title", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_not_collected


def test_vitest_proof_import_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(
        monkeypatch,
        [
            (1, 'Error: failed to load frontend/src/x.test.ts\n' + _VITEST_EMPTY_JSON),
            (1, 'Error: failed to load frontend/src/x.test.ts\n' + _VITEST_EMPTY_JSON),
        ],
    )
    result = pr.run_proof("frontend/src/x.test.ts", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_import_failed


def test_vitest_unrelated_suite_import_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(
        monkeypatch,
        [
            (1, _VITEST_EMPTY_JSON),
            (1, "Error: failed to load frontend/src/other.test.ts\n" + _VITEST_EMPTY_JSON),
        ],
    )
    result = pr.run_proof("frontend/src/x.test.ts", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.BLOCKED
    assert result.reason == pr.ReasonCode.unrelated_suite_import_failed


def test_vitest_too_broad(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(0, _VITEST_BROAD_JSON)])
    result = pr.run_proof("frontend/src/x.test.ts", tmp_path, require_narrow=True)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_too_broad
    assert result.collected == 2


def test_vitest_runner_unavailable(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(127, "command not found: npx")])
    result = pr.run_proof("frontend/src/x.test.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.runner_unavailable


def test_vitest_runner_error(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(124, "timed out")])
    result = pr.run_proof("frontend/src/x.test.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.runner_error


def test_vitest_infrastructure_unavailable(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    _patch_run_sequence(monkeypatch, [(1, _VITEST_SKIP_JSON + "\nSKIPPED-BLOCKING: db unavailable")])
    result = pr.run_proof("frontend/src/x.test.ts", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.BLOCKED
    assert result.reason == pr.ReasonCode.infrastructure_unavailable


# --- browser (playwright) -------------------------------------------------------


def test_browser_proof_passed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(monkeypatch, [(0, "Total: 1 tests in 1 file"), (0, "1 passed (2s)")])
    result = pr.run_proof("e2e/tests/x.spec.ts::my title", tmp_path)
    assert result.outcome == pr.Outcome.PASS
    assert result.runner == "browser"


def test_browser_proof_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(monkeypatch, [(0, "Total: 1 tests in 1 file"), (1, "1 failed (2s)")])
    result = pr.run_proof("e2e/tests/x.spec.ts::my title", tmp_path)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_failed


def test_browser_proof_skipped(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(monkeypatch, [(0, "Total: 1 tests in 1 file"), (0, "1 skipped (0s)")])
    result = pr.run_proof("e2e/tests/x.spec.ts::my title", tmp_path)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_skipped


def test_browser_proof_not_collected(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(monkeypatch, [(0, "Total: 0 tests in 0 files"), (0, "Total: 5 tests in 3 files")])
    result = pr.run_proof("e2e/tests/x.spec.ts::nonexistent title", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_not_collected


def test_browser_proof_import_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(
        monkeypatch,
        [
            (0, "Total: 0 tests in 0 files"),
            (0, "Error: failed to load e2e/tests/x.spec.ts\nTotal: 0 tests in 0 files"),
        ],
    )
    result = pr.run_proof("e2e/tests/x.spec.ts", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.proof_import_failed


def test_browser_unrelated_suite_import_failed(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(
        monkeypatch,
        [
            (0, "Total: 0 tests in 0 files"),
            (0, "Error: failed to load e2e/tests/other.spec.ts\nTotal: 0 tests in 0 files"),
        ],
    )
    result = pr.run_proof("e2e/tests/x.spec.ts", tmp_path, require_narrow=False)
    assert result.outcome == pr.Outcome.BLOCKED
    assert result.reason == pr.ReasonCode.unrelated_suite_import_failed


def test_browser_too_broad(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(
        monkeypatch,
        [(0, "Total: 3 tests in 1 file\n  [chromium] > x.spec.ts:1:1 > describe > test a\n  [chromium] > x.spec.ts:2:1 > describe > test b\n")],
    )
    result = pr.run_proof("e2e/tests/x.spec.ts", tmp_path, require_narrow=True)
    assert result.outcome == pr.Outcome.FAIL
    assert result.reason == pr.ReasonCode.proof_too_broad
    assert result.collected == 3


def test_browser_runner_unavailable(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(monkeypatch, [(127, "command not found: npx")])
    result = pr.run_proof("e2e/tests/x.spec.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.runner_unavailable


def test_browser_runner_error(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(monkeypatch, [(124, "timed out")])
    result = pr.run_proof("e2e/tests/x.spec.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.ERROR
    assert result.reason == pr.ReasonCode.runner_error


def test_browser_infrastructure_unavailable(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    _patch_run_sequence(
        monkeypatch,
        [(0, "Total: 1 tests in 1 file"), (1, "1 skipped (0s)\nSKIPPED-BLOCKING: db unavailable")],
    )
    result = pr.run_proof("e2e/tests/x.spec.ts::t", tmp_path)
    assert result.outcome == pr.Outcome.BLOCKED
    assert result.reason == pr.ReasonCode.infrastructure_unavailable


# --- targeting ------------------------------------------------------------------


def test_pytest_target_uses_double_colon_nodeid_unchanged(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "tests/test_x.py")
    calls = _patch_run_sequence(monkeypatch, [(0, "1 test collected"), (0, "1 passed")])
    pr.run_proof("tests/test_x.py::test_one", tmp_path)
    assert any("tests/test_x.py::test_one" in " ".join(c) for c in calls)


def test_vitest_target_uses_dash_t_flag(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "frontend/src/x.test.ts")
    calls = _patch_run_sequence(monkeypatch, [(0, _VITEST_PASS_JSON)])
    pr.run_proof("frontend/src/x.test.ts::my title", tmp_path)
    assert any("-t" in c for c in calls)


def test_browser_target_uses_grep_flag(tmp_path: Path, monkeypatch) -> None:
    _touch(tmp_path, "e2e/tests/x.spec.ts")
    calls = _patch_run_sequence(monkeypatch, [(0, "Total: 1 tests in 1 file"), (0, "1 passed")])
    pr.run_proof("e2e/tests/x.spec.ts::my title", tmp_path)
    assert any("--grep" in c for c in calls)


# --- proof_kind_for -------------------------------------------------------------


def test_proof_kind_for_e2e_is_browser() -> None:
    assert pr.proof_kind_for("e2e/tests/x.spec.ts") == "browser"


def test_proof_kind_for_frontend_test_ts_is_vitest() -> None:
    assert pr.proof_kind_for("frontend/src/x.test.ts") == "vitest"


def test_proof_kind_for_py_is_pytest() -> None:
    assert pr.proof_kind_for("tests/test_x.py") == "pytest"


# --- real-runner smoke (offline, not mocked) ------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_real_pytest_proof_with_nodeid_passes() -> None:
    """A real, currently-passing pytest node in this repo, run for real."""
    result = pr.run_proof(
        "tests/harness/test_store.py::test_load_tasks_returns_empty_list_when_tasks_dir_missing",
        REPO_ROOT,
        require_narrow=True,
    )
    assert result.outcome == pr.Outcome.PASS, result.output_tail
    assert result.collected == 1


def test_real_pytest_whole_multi_test_file_require_narrow_true_is_too_broad() -> None:
    result = pr.run_proof("tests/harness/test_store.py", REPO_ROOT, require_narrow=True)
    assert result.reason == pr.ReasonCode.proof_too_broad
    assert (result.collected or 0) > 1


def test_real_pytest_whole_multi_test_file_require_narrow_false_passes() -> None:
    result = pr.run_proof("tests/harness/test_store.py", REPO_ROOT, require_narrow=False)
    assert result.outcome == pr.Outcome.PASS, result.output_tail
