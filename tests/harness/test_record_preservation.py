"""Fix 07 (docs/harness-fixes/07-record-preservation.md) — tools preserve
what humans wrote.

At HEAD before this fix, every writer under `tools/harness/` (`check.py
--write`, `gate.py`, `retrieve.py reconcile`, `review.py`, `risk.py
verify`) loads a record with the plain-dict reader, rebuilds/mutates that
plain dict, and dumps the WHOLE thing back with `yaml.safe_dump` — which
has no concept of comments, blank-line grouping, quote style, or
block-scalar style, so all of that is silently discarded on every write.
Evidence at HEAD (see the design doc): `TASK-0005.yaml`'s DEC-0005-A..G
header comment block, present when the file was first committed, has 0
comment lines today.

Each test below builds a small, comment-rich fixture record, runs ONE
writer against it, and asserts every part of the file OUTSIDE that
writer's declared ownership (docs/harness-fixes/07-record-preservation.md
§2's table) survives byte-for-byte — comments, blank lines, quote style,
block-scalar style included. Ownership is checked at TOP-LEVEL-key
granularity (masking the writer's owned top-level key blocks and diffing
what's left) — coarser than the design's per-field table for gate.py/
review.py (whose owned keys, `gates.developer_loop`/`gates.agentic_loop`,
are both inside the single top-level `gates:` key), but sufficient to
prove the actual defect (a human-authored header, or an untouched
sibling field, surviving a write) without needing a structural YAML diff
tool this repo doesn't otherwise depend on.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

_TOP_LEVEL_KEY_RE = re.compile(r"^([A-Za-z0-9_]+):")


def _top_level_blocks(text: str) -> dict[str, tuple[int, int]]:
    """{key: (start_line, end_line)} (0-indexed, end exclusive) for each
    top-level (column-0) `key:` in a flat, block-style YAML document —
    exactly the shape every record under `.harness/` is written in."""
    lines = text.splitlines(keepends=True)
    starts: list[tuple[str, int]] = []
    for i, line in enumerate(lines):
        m = _TOP_LEVEL_KEY_RE.match(line)
        if m:
            starts.append((m.group(1), i))
    blocks: dict[str, tuple[int, int]] = {}
    for idx, (key, start) in enumerate(starts):
        end = starts[idx + 1][1] if idx + 1 < len(starts) else len(lines)
        blocks[key] = (start, end)
    return blocks


def _mask_owned_blocks(text: str, owned_top_level_keys: set[str]) -> str:
    """Every owned top-level key's block collapses to ONE placeholder line
    (not one placeholder per line it originally spanned) — an owned block
    growing, shrinking, or being newly appended (e.g. `updated_at`, absent
    from the fixture entirely before the writer adds it) must never shift
    the alignment of surrounding NON-owned content; only whether that
    non-owned content is identical is being asserted here."""
    lines = text.splitlines(keepends=True)
    blocks = _top_level_blocks(text)
    owned_ranges = sorted(
        (start, end) for key, (start, end) in blocks.items() if key in owned_top_level_keys
    )
    kept: list[str] = []
    i = 0
    while i < len(lines):
        consumed = False
        for start, end in owned_ranges:
            if start <= i < end:
                kept.append("<OWNED-BLOCK>\n")
                i = end
                consumed = True
                break
        if not consumed:
            kept.append(lines[i])
            i += 1
    return "".join(kept)


def _squash_consecutive_owned_blocks(text: str) -> str:
    """A writer legitimately ADDS an owned key that didn't exist before
    (`updated_at`, absent from every fixture here until the writer under
    test stamps it) — that inserts one more `<OWNED-BLOCK>` placeholder
    than the "before" text has, immediately adjacent to the pre-existing
    owned block's placeholder. That is not evidence of lost non-owned
    content; squash any RUN of consecutive placeholders to one before
    comparing, so only the relative order/content of non-owned lines is
    actually being asserted."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    for line in lines:
        if line == "<OWNED-BLOCK>\n" and out and out[-1] == "<OWNED-BLOCK>\n":
            continue
        out.append(line)
    return "".join(out)


def _strip_trailing_owned_blocks(text: str) -> str:
    """A BRAND NEW owned key absent from the fixture entirely (`updated_at`,
    `reconciliation` — every writer here stamps at least one) is appended
    at the END of the record by ordinary dict-key-append semantics (an
    ALREADY-PRESENT owned key, like `gates`, keeps its original position
    and is handled by `_mask_owned_blocks`/`_squash_consecutive_owned_blocks`
    already). Trailing placeholder(s) on either side of the comparison are
    exactly that append — strip them (and the blank lines they may leave)
    from both sides equally before the final comparison."""
    lines = text.splitlines(keepends=True)
    while lines and lines[-1] in ("<OWNED-BLOCK>\n", "\n"):
        lines.pop()
    return "".join(lines)


def _assert_non_owned_survives(before: str, after: str, owned_top_level_keys: set[str]) -> None:
    masked_before = _strip_trailing_owned_blocks(
        _squash_consecutive_owned_blocks(_mask_owned_blocks(before, owned_top_level_keys))
    )
    masked_after = _strip_trailing_owned_blocks(
        _squash_consecutive_owned_blocks(_mask_owned_blocks(after, owned_top_level_keys))
    )
    assert masked_before == masked_after, (
        f"content outside the owned key(s) {owned_top_level_keys} changed:\n"
        f"--- before (masked) ---\n{masked_before}\n--- after (masked) ---\n{masked_after}"
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _init_scripted_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-q")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")


# --- §2: per-writer preservation ---------------------------------------------


_TASK_FIXTURE = """\
# DEC-TEST-A: chose approach X over Y because of constraint Z
# DEC-TEST-B: this decision spans
#   multiple comment lines on purpose
id: TASK-9001
title: "fixture task"  # inline comment on title, deliberately quoted
status: gated
agent: implementer-agent

# blank-line-separated section, single-quoted scalar in the list below
predicted_files:
- 'src/foo.py'
- src/bar.py

contracts_touched: []

block_note: >
  This is a folded block scalar
  spanning multiple lines, on purpose.

gates:
  developer_loop:
    status: pending
    base_sha:
    head_sha:
    tree_clean:
    command:
    evidence:
    evidence_digest:
    reviewer:
    implementer:
    ran_at:
  agentic_loop:
    status: pending
    base_sha:
    head_sha:
    tree_clean:
    command:
    evidence:
    evidence_digest:
    diff_sha256:
    reviewer:
    implementer:
    ran_at:
  browser_qa:
    status: pending
    base_sha:
    head_sha:
    tree_clean:
    command:
    evidence:
    evidence_digest:
    reviewer:
    implementer:
    ran_at:

commits: []
"""


def test_gate_py_write_results_preserves_non_owned_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.harness import gate

    harness_dir = tmp_path / ".harness"
    tasks_dir = harness_dir / "tasks"
    tasks_dir.mkdir(parents=True)
    task_path = tasks_dir / "TASK-9001.yaml"
    task_path.write_text(_TASK_FIXTURE, encoding="utf-8")
    before = task_path.read_text(encoding="utf-8")

    stub = gate.GateResult(status="pass", evidence="fixture evidence", command="pytest -q")
    monkeypatch.setattr(gate, "run_developer_loop", lambda dry_run, **kwargs: stub)
    monkeypatch.setattr(gate, "run_agentic_loop", lambda dry_run: stub)
    monkeypatch.setattr(gate, "run_browser_qa", lambda dry_run, task_id=None: stub)

    # Not asserting rc == 0: _write_results runs (and writes) regardless of
    # the overall gate's pass/fail exit code — this fixture is not a real
    # git repo and has no agentic_loop review, so the OVERALL gate fails
    # closed (a correct, unrelated behavior); what this test cares about is
    # that the write itself happened and preserved everything non-owned.
    gate.main(["TASK-9001", "--harness-dir", str(harness_dir)])

    after = task_path.read_text(encoding="utf-8")
    assert after != before, "gate.py did not actually write anything — the test would pass vacuously"
    _assert_non_owned_survives(before, after, {"gates", "updated_at"})
    # sanity: the owned key really did change to what gate.py was told to record
    assert "status: pass" in after


def test_review_py_write_verdict_preserves_non_owned_content(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_scripted_repo(repo)
    (repo / "f.py").write_text("# x\n", encoding="utf-8")
    # The fixture task record is committed together with "base" (not
    # added afterward) so `head_sha` captured below is still current HEAD
    # when review.py runs — an extra commit adding it AFTER head_sha would
    # need this fixture task to declare `commits:`, which it deliberately
    # doesn't (this test is about preservation, not commit-anchoring).
    # It's tracked, not left untracked, so `git status --porcelain` reports
    # a per-file line tree_is_clean's ignore_path exemption can match —
    # an untracked `.harness/` directory instead reports as one porcelain
    # line for the WHOLE directory, which the exemption can't match.
    harness_dir = repo / ".harness"
    tasks_dir = harness_dir / "tasks"
    tasks_dir.mkdir(parents=True)
    task_path = tasks_dir / "TASK-9001.yaml"
    task_path.write_text(_TASK_FIXTURE, encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "base")
    base_sha = _run_git(repo, "rev-parse", "HEAD")
    (repo / "f.py").write_text("# y\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "change")
    head_sha = _run_git(repo, "rev-parse", "HEAD")

    before = task_path.read_text(encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable, "-m", "tools.harness.review", "TASK-9001",
            "--verdict", "pass", "--range", f"{base_sha}..{head_sha}",
            "--reviewer", "reviewer-agent", "--repo-root", str(repo),
        ],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    after = task_path.read_text(encoding="utf-8")
    assert after != before
    _assert_non_owned_survives(before, after, {"gates", "updated_at"})
    assert "status: pass" in after


def test_retrieve_reconcile_preserves_non_owned_content(tmp_path: Path) -> None:
    from tools.harness import retrieve

    repo = tmp_path / "repo"
    _init_scripted_repo(repo)
    (repo / "f.py").write_text("# x\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "base")
    base_sha = _run_git(repo, "rev-parse", "HEAD")
    (repo / "f.py").write_text("# y\n", encoding="utf-8")
    (repo / "g.py").write_text("# new\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "change")
    head_sha = _run_git(repo, "rev-parse", "HEAD")

    harness_dir = tmp_path / ".harness"
    task_path = harness_dir / "tasks" / "TASK-9001.yaml"
    task_path.parent.mkdir(parents=True)
    task_path.write_text(_TASK_FIXTURE, encoding="utf-8")
    before = task_path.read_text(encoding="utf-8")

    block = retrieve.reconcile(harness_dir, repo, "TASK-9001", f"{base_sha}..{head_sha}")
    assert block["unpredicted"]  # sanity: g.py really is unpredicted

    after = task_path.read_text(encoding="utf-8")
    assert after != before
    _assert_non_owned_survives(before, after, {"reconciliation", "updated_at"})


_RISK_FIXTURE = """\
# top-of-file note: this risk yaml is a preservation-test fixture
task: TASK-9001
production_impacting: false  # inline note

surfaces:
- id: fixture-surface
  route: "GET /fixture"
  actors:
    matrix:
    - role: owner
      allowed: true
      expect: 200
  state:
    persists: []
    before: "n/a"
    after: "n/a"
    illegal_transitions: []
  atomicity:
    mechanism: none
    midway_failure: "n/a"
  concurrency:
    contended: []
    interleavings: []
    accepted_race:
  trust:
    inputs: []
    below_ui_reachable: false
  evidence:
  - claim: "fixture claim"
    proof: tests/harness/test_record_preservation.py::test_fixture_proof_target_passes
    kind: unit
    disposition: blocking
    required_by: prototype
"""


def test_fixture_proof_target_passes() -> None:
    """The proof target `_RISK_FIXTURE` above points at — exists so
    `risk.py verify` has a real, narrow (via `::nodeid`), passing proof to
    run against; not itself testing anything about fix 07."""
    assert True


def test_risk_py_verify_preserves_non_owned_content(tmp_path: Path) -> None:
    risk_path = tmp_path / "TASK-9001.risk.yaml"
    risk_path.write_text(_RISK_FIXTURE, encoding="utf-8")
    before = risk_path.read_text(encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "tools.harness.risk", "verify", str(risk_path)],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    after = risk_path.read_text(encoding="utf-8")
    assert after != before
    _assert_non_owned_survives(before, after, {"surfaces", "updated_at"})
    assert "verified_sha" in after


_INVARIANT_FIXTURE = """\
id: INV-TEST-9001
# this statement explains the invariant's scope and history
statement: >
  A fixture invariant statement, folded across
  multiple lines on purpose.
severity: high
derived_from: []
proof:
  path: tests/harness/test_record_preservation.py
  command: pytest -q
proof_kind: static
quantification: universal
proof_status: passing
created_at: 2026-08-25
last_verified: 2026-08-25
superseded_by:
state: ACTIVE
"""
# ^ `superseded_by:` deliberately written blank, not `superseded_by: null` —
# ruamel's round-trip dumper always represents None as blank regardless of
# how it was originally written (unlike quote style or block-scalar style,
# which it DOES preserve), so a literal `null` is one of the normalisations
# fix 07 §4's one-time ledger pass performs. Writing the fixture in ruamel's
# own already-normalised form keeps this test about WRITER ownership, not
# about re-proving a known, unavoidable ruamel representer behavior.


def test_check_py_stamp_invariant_preserves_non_owned_content(tmp_path: Path) -> None:
    from tools.harness.check import _stamp_invariant

    harness_dir = tmp_path / ".harness"
    inv_path = harness_dir / "learned" / "invariants" / "INV-TEST-9001.yaml"
    inv_path.parent.mkdir(parents=True)
    inv_path.write_text(_INVARIANT_FIXTURE, encoding="utf-8")
    before = inv_path.read_text(encoding="utf-8")

    _stamp_invariant(harness_dir, "INV-TEST-9001", proof_status="broken")

    after = inv_path.read_text(encoding="utf-8")
    assert after != before
    _assert_non_owned_survives(before, after, {"proof_status"})
    assert "proof_status: broken" in after


# --- §3: dry-run is byte-preserving; check.py without --write writes nothing --


def test_reconcile_dry_run_leaves_the_file_hash_unchanged(tmp_path: Path) -> None:
    from tools.harness import retrieve

    repo = tmp_path / "repo"
    _init_scripted_repo(repo)
    (repo / "f.py").write_text("# x\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "base")
    base_sha = _run_git(repo, "rev-parse", "HEAD")
    (repo / "f.py").write_text("# y\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "change")
    head_sha = _run_git(repo, "rev-parse", "HEAD")

    harness_dir = tmp_path / ".harness"
    task_path = harness_dir / "tasks" / "TASK-9001.yaml"
    task_path.parent.mkdir(parents=True)
    task_path.write_text(_TASK_FIXTURE, encoding="utf-8")
    before_hash = _sha256(task_path)

    retrieve.reconcile(harness_dir, repo, "TASK-9001", f"{base_sha}..{head_sha}", dry_run=True)

    assert _sha256(task_path) == before_hash


def test_risk_verify_dry_run_leaves_the_file_hash_unchanged(tmp_path: Path) -> None:
    risk_path = tmp_path / "TASK-9001.risk.yaml"
    risk_path.write_text(_RISK_FIXTURE, encoding="utf-8")
    before_hash = _sha256(risk_path)

    result = subprocess.run(
        [sys.executable, "-m", "tools.harness.risk", "verify", str(risk_path), "--dry-run"],
        cwd=str(REPO_ROOT), capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _sha256(risk_path) == before_hash


def test_check_py_without_write_flag_modifies_nothing_under_harness_dir(tmp_path: Path) -> None:
    """check.py's own §3 acceptance test: hash every file under a fixture
    `.harness/` before and after a plain (no `--write`) run; none may
    change.

    Deliberately uses a throwaway one-line proof file INSIDE `tmp_path`
    (via `repo_root=tmp_path`), not a proof pointing back at THIS test
    suite — `check.run_all` genuinely EXECUTES every ACTIVE invariant's
    proof (that's the whole point of proof liveness), and a proof
    pointing at `test_record_preservation.py` would make this very test
    file collect and run itself recursively — including this test itself,
    calling `check.run_all` again, spawning another nested pytest
    process, without end. Confirmed live: an early draft of this test did
    exactly that and had to be killed after it forked dozens of pytest
    subprocesses."""
    from tools.harness import check

    harness_dir = tmp_path / ".harness"
    (tmp_path / "fixture_proof.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    inv_path = harness_dir / "learned" / "invariants" / "INV-TEST-9002.yaml"
    inv_path.parent.mkdir(parents=True)
    inv_path.write_text(
        _INVARIANT_FIXTURE
        .replace("INV-TEST-9001", "INV-TEST-9002")
        .replace("path: tests/harness/test_record_preservation.py", "path: fixture_proof.py"),
        encoding="utf-8",
    )

    def _hash_tree(root: Path) -> dict[str, str]:
        return {str(p): _sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}

    before = _hash_tree(harness_dir)
    check.run_all(harness_dir, write=False, repo_root=tmp_path)
    after = _hash_tree(harness_dir)

    assert before == after


# --- §4: the real ledger round-trips cleanly ----------------------------------


def test_real_ledger_round_trips_byte_identical() -> None:
    """Every `.harness/**/*.yaml` file, loaded with load_roundtrip and
    immediately dumped again with dump_roundtrip (no field touched),
    reproduces its ORIGINAL bytes exactly. This is fix 07 §4's central
    claim: the round-trip loader/dumper pair is lossless over this repo's
    real ledger, not just over a hand-built fixture. GREEN for this test
    requires the one-time mechanical normalisation pass §4 describes —
    see the fix's report for which files that pass touched."""
    import io

    from tools.harness._yaml import _make_rt_yaml, load_roundtrip

    harness_dir = REPO_ROOT / ".harness"
    yaml_files = sorted(harness_dir.rglob("*.yaml"))
    assert yaml_files, "no .harness/**/*.yaml files found — this test would pass vacuously"

    mismatches: list[str] = []
    for path in yaml_files:
        original = path.read_bytes()
        try:
            data = load_roundtrip(path)
        except Exception as exc:  # noqa: BLE001 - report, don't hide, a load failure
            mismatches.append(f"{path}: failed to load_roundtrip: {exc}")
            continue
        buf = io.StringIO()
        _make_rt_yaml().dump(data, buf)
        dumped = buf.getvalue().encode("utf-8")
        if dumped != original:
            mismatches.append(f"{path}: round-trip bytes differ")

    assert not mismatches, "non-round-tripping ledger file(s):\n" + "\n".join(mismatches)
