"""Failure classification (design.md §4) and evidence parsing.

The load-bearing distinction this file protects: a test that DID NOT RUN
(`proof_skipped`, `proof_not_collected`) must never render as a failed test,
and an infrastructure outage must never render as a code failure.
"""

from __future__ import annotations

import pytest

from tools.controlplane import derive
from tools.controlplane.model import Confidence, FailureClass


@pytest.mark.parametrize(
    ("reason_code", "expected_class", "expected_confidence"),
    [
        ("proof_failed", FailureClass.TEST, Confidence.HIGH),
        ("proof_skipped", FailureClass.VERIFICATION, Confidence.HIGH),
        ("proof_not_collected", FailureClass.VERIFICATION, Confidence.HIGH),
        ("proof_too_broad", FailureClass.VERIFICATION, Confidence.HIGH),
        ("proof_import_failed", FailureClass.CODE, Confidence.MEDIUM),
        ("unrelated_suite_import_failed", FailureClass.ENVIRONMENT, Confidence.HIGH),
        ("runner_unavailable", FailureClass.INFRASTRUCTURE, Confidence.HIGH),
        ("infrastructure_unavailable", FailureClass.INFRASTRUCTURE, Confidence.HIGH),
        ("runner_error", FailureClass.UNKNOWN, Confidence.LOW),
        ("proof_file_missing", FailureClass.PROVENANCE, Confidence.HIGH),
    ],
)
def test_reason_code_table(
    reason_code: str, expected_class: FailureClass, expected_confidence: Confidence
) -> None:
    fc = derive.classify_failure(gate_name="developer_loop", reason_code=reason_code)
    assert fc is not None
    assert fc.failure_class is expected_class
    assert fc.confidence is expected_confidence
    assert fc.reason_code == reason_code


def test_did_not_run_codes_are_flagged_as_not_executed() -> None:
    for code in ("proof_skipped", "proof_not_collected"):
        fc = derive.classify_failure(gate_name="developer_loop", reason_code=code)
        assert fc is not None
        assert fc.test_executed is False
        assert "did not run" in fc.note.lower()


def test_a_real_test_failure_is_marked_executed() -> None:
    fc = derive.classify_failure(gate_name="developer_loop", reason_code="proof_failed")
    assert fc is not None
    assert fc.test_executed is True


def test_staleness_is_verification_not_a_code_failure() -> None:
    fc = derive.classify_failure(gate_name="developer_loop", stale=True)
    assert fc is not None
    assert fc.failure_class is FailureClass.VERIFICATION
    assert fc.confidence is Confidence.HIGH
    assert fc.test_executed is not False or "evidence" in fc.note.lower()


def test_diff_sha256_mismatch_is_provenance() -> None:
    fc = derive.classify_failure(gate_name="agentic_loop", diff_sha256_mismatch=True)
    assert fc is not None
    assert fc.failure_class is FailureClass.PROVENANCE
    assert fc.confidence is Confidence.HIGH


def test_browser_fail_with_artifacts_is_test_medium_and_flags_artifact_availability() -> None:
    fc = derive.classify_failure(
        gate_name="browser_qa",
        reason_code=None,
        gate_failed=True,
        evidence_artifacts={"path": ".harness/evidence/x", "file_count": 3},
        artifact_present=False,
    )
    assert fc is not None
    assert fc.failure_class is FailureClass.TEST
    assert fc.confidence is Confidence.MEDIUM
    assert fc.artifact_available is False


def test_gate_fail_with_no_reason_code_is_unknown_low() -> None:
    fc = derive.classify_failure(gate_name="agentic_loop", reason_code=None, gate_failed=True)
    assert fc is not None
    assert fc.failure_class is FailureClass.UNKNOWN
    assert fc.confidence is Confidence.LOW


def test_a_clean_passing_gate_has_no_classification() -> None:
    assert derive.classify_failure(gate_name="developer_loop", reason_code="proof_passed") is None
    assert derive.classify_failure(gate_name="developer_loop") is None


def test_an_unknown_reason_code_is_unknown_not_a_crash() -> None:
    fc = derive.classify_failure(gate_name="developer_loop", reason_code="something_new")
    assert fc is not None
    assert fc.failure_class is FailureClass.UNKNOWN


# --- evidence parsing ---------------------------------------------------


def test_pytest_summary_line_is_parsed() -> None:
    counts = derive.parse_test_counts(
        "$ python3 -m pytest -q exit=0\n1413 passed, 1 skipped, 38 warnings in 78.52s\n",
        gate_name="developer_loop",
    )
    assert counts.available
    assert counts.passed == 1413
    assert counts.skipped == 1
    assert counts.failed == 0
    assert "pytest" in counts.sources


def test_pytest_failure_summary_is_parsed() -> None:
    counts = derive.parse_test_counts(
        "2 failed, 1410 passed, 1 skipped in 80.01s", gate_name="developer_loop"
    )
    assert counts.failed == 2
    assert counts.passed == 1410


def test_vitest_summary_line_is_parsed() -> None:
    counts = derive.parse_test_counts(
        "Test Files  12 passed (12)\n Tests  99 passed (99)\n", gate_name="developer_loop"
    )
    assert counts.available
    assert counts.passed == 99
    assert counts.discovered == 99
    assert "vitest" in counts.sources


def test_vitest_mixed_summary_is_parsed() -> None:
    counts = derive.parse_test_counts("Tests  2 failed | 97 passed (99)", gate_name="developer_loop")
    assert counts.failed == 2
    assert counts.passed == 97
    assert counts.discovered == 99


def test_playwright_counts_are_labelled_playwright_on_the_browser_gate() -> None:
    counts = derive.parse_test_counts("  12 passed (34.5s)", gate_name="browser_qa")
    assert counts.available
    assert counts.passed == 12
    assert counts.sources == ("playwright",)


def test_unparseable_evidence_is_unavailable_with_a_reason_never_zero() -> None:
    counts = derive.parse_test_counts("no summary here at all", gate_name="developer_loop")
    assert not counts.available
    assert counts.reason
    assert counts.passed is None and counts.failed is None


def test_absent_evidence_is_unavailable() -> None:
    counts = derive.parse_test_counts(None, gate_name="developer_loop")
    assert not counts.available
    assert "no evidence" in counts.reason.lower()
