"""check.py's mechanical validation of `.harness/attestation-paths.yaml`
itself — the allowlist that fix 01 introduces (see
docs/harness-fixes/01-attestation-freshness.md). A forbidden pattern (one
that could match anything under src/, tests/, tools/, frontend/src/, e2e/,
migrations/, or the harness's own schema/risk/sanctioned-exceptions/
attestation-paths files) must be a blocking finding, and so must a missing
or unloadable allowlist file — "unclassified = stale" has to be paired with
"the classifier itself is checked", or the allowlist becomes an unaudited
trust surface.
"""
from __future__ import annotations

from pathlib import Path

from tools.harness import check


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# 9. check.py on a temp harness dir with a forbidden pattern ->
# attestation.forbidden_pattern blocking finding.
def test_forbidden_pattern_is_a_blocking_finding(tmp_path: Path) -> None:
    _write(
        tmp_path / ".harness" / "attestation-paths.yaml",
        "version: 1\npatterns:\n  - '^tools/.*'\n",
    )

    findings = check.check_attestation_allowlist(repo_root=tmp_path)

    blocking_ids = [f.check_id for f in findings if f.blocking]
    assert "attestation.forbidden_pattern" in blocking_ids
    forbidden_finding = next(f for f in findings if f.check_id == "attestation.forbidden_pattern")
    assert "^tools/.*" in forbidden_finding.record


# 10. Allowlist absent -> attestation.allowlist_unloadable blocking finding.
def test_missing_allowlist_is_a_blocking_finding(tmp_path: Path) -> None:
    findings = check.check_attestation_allowlist(repo_root=tmp_path)

    blocking_ids = [f.check_id for f in findings if f.blocking]
    assert "attestation.allowlist_unloadable" in blocking_ids


def test_malformed_version_is_a_blocking_finding(tmp_path: Path) -> None:
    _write(tmp_path / ".harness" / "attestation-paths.yaml", "version: 2\npatterns: []\n")

    findings = check.check_attestation_allowlist(repo_root=tmp_path)

    blocking_ids = [f.check_id for f in findings if f.blocking]
    assert "attestation.allowlist_unloadable" in blocking_ids


def test_valid_allowlist_produces_no_findings(tmp_path: Path) -> None:
    _write(
        tmp_path / ".harness" / "attestation-paths.yaml",
        "version: 1\npatterns:\n  - '^docs/dreams/[^/]+\\.md$'\n",
    )

    findings = check.check_attestation_allowlist(repo_root=tmp_path)

    assert findings == []


def test_check_attestation_allowlist_is_wired_into_run_all() -> None:
    """The real repo's own `.harness/attestation-paths.yaml` (added in this
    fix's GREEN commit) must be exercised by run_all, not just directly
    callable — otherwise a forbidden pattern landing on this repo's real
    allowlist would go unnoticed by `python3 -m tools.harness.check`."""
    import inspect

    source = inspect.getsource(check.run_all)
    assert "check_attestation_allowlist" in source
