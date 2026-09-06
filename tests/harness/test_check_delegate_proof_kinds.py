"""Harness batch [S1] — `check.py --delegate-proof-kinds infra,browser`.

The harness-check CI job has no compose Postgres and no Playwright, so at a
clean sha `check` still exits 1 on the one `proof_kind: infra` invariant
(`proof.skipped_blocking`) and the one `proof_kind: browser` invariant
(`proof.blocked`). Both claims ARE proven in CI — by python-ci /
test-and-typecheck (infra suite against a service Postgres, no
SKIPPED-BLOCKING) and harness-gate / browser-qa (the Playwright suite).
Re-running them inside harness-check is duplication that can only be red.

The flag says: for these proof kinds, do NOT run the proof here; emit a
non-blocking `proof.delegated` finding naming the CI job that proves it.
Fail-closed: only `infra` and `browser` are legal; anything else is an
argparse error (exit 2); combining with `--write` is refused (exit 2) because
delegation must never stamp `proof_status`.

Every test here drives `check.main(argv)` against a fixture `.harness` tree
in tmp_path — never the real ledger — with `run_proof` replaced by a
recorder so "was this proof executed" is observed, not inferred.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.harness import check
from tools.harness._proof_runner import Outcome, ProofRun, ReasonCode
from tests.harness.test_check import (
    _ALL_CATEGORIES_ABSENT_DECLARATION,
    _active_invariant,
    _gate,
    _make_harness,
    _write_yaml,
)

INFRA_JOB = "python-ci / test-and-typecheck"
BROWSER_JOB = "harness-gate / browser-qa"


class _Recorder:
    """Stands in for `run_proof`; remembers every proof path it was asked to
    execute and answers PASS so the fixture reads clean apart from what the
    test under scrutiny introduces."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def __call__(self, path: str, repo_root: Path, *, require_narrow: bool) -> ProofRun:
        self.paths.append(path)
        return ProofRun(
            outcome=Outcome.PASS,
            reason=ReasonCode.proof_passed,
            runner="pytest",
            target=path,
            collected=1,
            passed=1,
            skipped=0,
            output_tail="",
            detail="1 passed",
        )


def _clean_fixture(tmp_path: Path, invariants: list[dict]) -> Path:
    """A fully consistent ledger + repo (mirrors
    test_check.test_main_exits_zero_when_clean) carrying exactly the given
    ACTIVE invariants, each with an existing proof file."""
    harness_dir = _make_harness(
        tmp_path,
        # `tier: exempt` — S2's analysis-completeness rule (fix16 U2) otherwise
        # reports this fixture's analysis-less task; the same sibling edit S2
        # made to test_check.py's clean fixtures.
        tasks=[
            {
                "id": "TASK-0001",
                "phase": 0,
                "status": "proposed",
                "tier": "exempt",
                "gates": {"developer_loop": _gate()},
            }
        ],
    )
    evals = []
    for inv in invariants:
        proof_path = tmp_path / inv["proof"]["path"]
        proof_path.parent.mkdir(parents=True, exist_ok=True)
        if not proof_path.exists():
            proof_path.write_text("def test_ok(): assert True\n", encoding="utf-8")
        _write_yaml(harness_dir / "learned" / "invariants" / f"{inv['id']}.yaml", inv)
        evals.append(
            {"invariant": inv["id"], "proves": "x", "location": inv["proof"]["path"], "status": "passing"}
        )
    _write_yaml(harness_dir / "learned" / "evals" / "README.yaml", {"evals": evals})
    (tmp_path / "IMPLEMENTATION_LOOP.md").write_text("x", encoding="utf-8")
    (harness_dir / "attestation-paths.yaml").write_text(
        "version: 1\npatterns:\n  - '^docs/dreams/[^/]+\\.md$'\n", encoding="utf-8"
    )
    _write_yaml(harness_dir / "learned" / "repo-model" / "index.yaml", _ALL_CATEGORIES_ABSENT_DECLARATION)
    return harness_dir


def _infra_inv(iid: str = "INV-TEST-0101") -> dict:
    return _active_invariant(
        iid, "tests/infra/test_db.py", "python3 -m pytest -q tests/infra/test_db.py", proof_kind="infra"
    )


def _browser_inv(iid: str = "INV-TEST-0102", **overrides: object) -> dict:
    return _active_invariant(iid, "e2e/tests/smoke.spec.ts", "cd e2e && npx playwright test", **overrides)


def _static_inv(iid: str = "INV-TEST-0103") -> dict:
    return _active_invariant(
        iid, "tests/invariants/test_static.py", "python3 -m pytest -q tests/invariants/test_static.py", proof_kind="static"
    )


def _run_main(
    tmp_path: Path, harness_dir: Path, *extra: str, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, str]:
    argv = ["--harness-dir", str(harness_dir), "--repo-root", str(tmp_path), *extra]
    try:
        rc = check.main(argv)
    except SystemExit as exc:  # argparse errors
        rc = int(exc.code) if exc.code is not None else 0
    out = capsys.readouterr()
    return rc, out.out, out.err


def _install(monkeypatch: pytest.MonkeyPatch, *, infra_consultable: bool) -> _Recorder:
    recorder = _Recorder()
    monkeypatch.setattr(check, "run_proof", recorder)
    if infra_consultable:
        monkeypatch.setattr(check, "_infra_available", lambda repo_root: True)
    else:

        def _must_not_be_consulted(repo_root: Path) -> bool:
            raise AssertionError("_infra_available consulted for a delegated infra invariant")

        monkeypatch.setattr(check, "_infra_available", _must_not_be_consulted)
    return recorder


# --- delegation semantics ---------------------------------------------------------


def test_delegated_infra_kind_is_not_executed_and_warns_with_the_delegate_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_infra_inv()])
    recorder = _install(monkeypatch, infra_consultable=False)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", "infra", capsys=capsys)

    assert rc == 0, (out, err)
    assert recorder.paths == [], "the delegated infra proof was executed"
    assert f"[WARN] proof.delegated INV-TEST-0101: proof_kind=infra not run here — delegated to {INFRA_JOB}" in out
    assert "0 blocking finding(s), 1 warning(s)" in out


def test_delegated_browser_kind_is_not_executed_and_warns_with_the_delegate_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_browser_inv(proof_kind="browser")])
    recorder = _install(monkeypatch, infra_consultable=True)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", "browser", capsys=capsys)

    assert rc == 0, (out, err)
    assert recorder.paths == [], "the delegated browser proof was executed"
    assert f"[WARN] proof.delegated INV-TEST-0102: proof_kind=browser not run here — delegated to {BROWSER_JOB}" in out


def test_static_invariant_still_runs_alongside_delegated_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_infra_inv(), _browser_inv(proof_kind="browser"), _static_inv()])
    recorder = _install(monkeypatch, infra_consultable=False)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", "infra,browser", capsys=capsys)

    assert rc == 0, (out, err)
    assert recorder.paths == ["tests/invariants/test_static.py"]
    assert out.count("proof.delegated") == 2
    assert "0 blocking finding(s), 2 warning(s)" in out


def test_effective_kind_is_resolved_the_way_proof_liveness_resolves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Explicit `proof_kind` wins; otherwise the kind is inferred from the
    command — the same rule check_proof_liveness already applies, not a
    fork of it. An invariant with no `proof_kind` but a playwright command
    is delegated as browser; one explicitly `static` with the same command
    is NOT delegated even though the inference would say browser."""
    inferred = _browser_inv("INV-TEST-0104")  # no proof_kind field
    explicit_static = _browser_inv("INV-TEST-0105", proof_kind="static")
    explicit_static["proof"] = {"path": "e2e/tests/other.spec.ts", "command": "cd e2e && npx playwright test other"}
    harness_dir = _clean_fixture(tmp_path, [inferred, explicit_static])
    recorder = _install(monkeypatch, infra_consultable=True)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", "browser", capsys=capsys)

    assert rc == 0, (out, err)
    assert "proof.delegated INV-TEST-0104: proof_kind=browser" in out
    assert "INV-TEST-0105" not in out
    assert recorder.paths == ["e2e/tests/other.spec.ts"]


def test_dead_proof_path_is_still_reported_for_a_delegated_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Delegation hands off EXECUTION, not ledger sanity: a proof.path that
    does not exist is observable from anywhere and stays blocking."""
    harness_dir = _clean_fixture(tmp_path, [_infra_inv()])
    (tmp_path / "tests/infra/test_db.py").unlink()
    _install(monkeypatch, infra_consultable=False)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", "infra", capsys=capsys)

    assert rc == 1, (out, err)
    assert "proof.dead_path INV-TEST-0101" in out
    assert "proof.delegated" not in out


# --- fail-closed CLI -------------------------------------------------------------


@pytest.mark.parametrize("illegal", ["static", "unit", "infra,typo", "Infra", ""])
def test_illegal_delegated_kind_is_an_argparse_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], illegal: str
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_static_inv()])
    recorder = _install(monkeypatch, infra_consultable=True)

    rc, out, err = _run_main(tmp_path, harness_dir, "--delegate-proof-kinds", illegal, capsys=capsys)

    assert rc == 2, (out, err)
    assert "infra" in err and "browser" in err, f"error must name the legal set; got: {err!r}"
    assert recorder.paths == [], "nothing may run once the flag is rejected"


def test_delegation_combined_with_write_is_refused_by_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_infra_inv()])
    recorder = _install(monkeypatch, infra_consultable=False)

    rc, out, err = _run_main(
        tmp_path, harness_dir, "--delegate-proof-kinds", "infra", "--write", capsys=capsys
    )

    assert rc == 2, (out, err)
    assert "proof_status" in err, f"refusal must say why (delegation must never stamp proof_status); got: {err!r}"
    assert recorder.paths == []


def test_run_all_itself_refuses_write_with_delegation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal lives at the engine boundary too, not only in argparse:
    tools/controlplane and tests call run_all directly."""
    harness_dir = _clean_fixture(tmp_path, [_infra_inv()])
    _install(monkeypatch, infra_consultable=False)

    raised: BaseException | None = None
    try:
        check.run_all(harness_dir, write=True, repo_root=tmp_path, delegate_proof_kinds=frozenset({"infra"}))
    except BaseException as exc:  # noqa: BLE001 — the assertion below names what was raised
        raised = exc

    assert isinstance(raised, ValueError) and "proof_status" in str(raised), f"raised {raised!r}"


# --- control: without the flag nothing changes -----------------------------------


def test_without_the_flag_the_infra_proof_is_executed_and_nothing_is_delegated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness_dir = _clean_fixture(tmp_path, [_infra_inv(), _static_inv()])
    recorder = _install(monkeypatch, infra_consultable=True)

    rc, out, err = _run_main(tmp_path, harness_dir, capsys=capsys)

    assert rc == 0, (out, err)
    assert sorted(recorder.paths) == ["tests/infra/test_db.py", "tests/invariants/test_static.py"]
    assert "proof.delegated" not in out
    assert "0 blocking finding(s), 0 warning(s)" in out


# --- batch integration R-D: a repeated flag accumulates, never silently drops ------


def test_a_repeated_flag_delegates_the_union_of_every_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--delegate-proof-kinds infra --delegate-proof-kinds browser` must mean
    the same as `infra,browser`. With argparse's default `store` action the
    last occurrence wins and infra is silently UN-delegated — its proof runs
    (and, in CI, fails for want of a stack) with no signal that the flag was
    narrowed. The infra recorder here is armed to fail if consulted."""
    harness_dir = _clean_fixture(tmp_path, [_infra_inv(), _browser_inv(proof_kind="browser"), _static_inv()])
    recorder = _install(monkeypatch, infra_consultable=False)

    rc, out, err = _run_main(
        tmp_path,
        harness_dir,
        "--delegate-proof-kinds",
        "infra",
        "--delegate-proof-kinds",
        "browser",
        capsys=capsys,
    )

    assert rc == 0, (out, err)
    assert recorder.paths == ["tests/invariants/test_static.py"], recorder.paths
    assert f"[WARN] proof.delegated INV-TEST-0101: proof_kind=infra not run here — delegated to {INFRA_JOB}" in out
    assert f"[WARN] proof.delegated INV-TEST-0102: proof_kind=browser not run here — delegated to {BROWSER_JOB}" in out
    assert "0 blocking finding(s), 2 warning(s)" in out


def test_run_all_itself_refuses_an_unknown_delegated_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine-boundary twin of the argparse rejection: a direct caller
    (tools/controlplane, a test) passing a kind that is not in
    DELEGATABLE_PROOF_KINDS gets a ValueError naming the legal set, before
    any ledger I/O (S1 review NB-4; landed with batch integration R-D)."""
    harness_dir = _clean_fixture(tmp_path, [_infra_inv()])
    recorder = _install(monkeypatch, infra_consultable=False)

    raised: BaseException | None = None
    try:
        check.run_all(harness_dir, write=False, repo_root=tmp_path, delegate_proof_kinds=frozenset({"static"}))
    except BaseException as exc:  # noqa: BLE001 — the assertion below names what was raised
        raised = exc

    assert isinstance(raised, ValueError), f"raised {raised!r}"
    assert "static" in str(raised) and "infra" in str(raised) and "browser" in str(raised), str(raised)
    assert recorder.paths == []
