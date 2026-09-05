"""fix16 U6 (docs/harness-fixes/16-analysis-before-change.md §2, §6):
`review.py --attest-analysis` is the ONLY sanctioned writer of
`reviewer_attestation` on `.harness/tasks/TASK-NNNN.analysis.yaml`.

`analysis.py lint` treats any hand-typed attestation as a hard finding
(`attestation.hand_written`), so before this mode existed the analysis-
before-change cycle had no legal completion step at all: every one of the
ledger's analysis files carried a null attestation with no tool able to
fill it. This mode closes that gap the same way the verdict mode closes
self-certified gates — identity-bound (reviewer must differ from the
task's `agent`, fix 14), refusable, and written through the round-trip
writer (fix 07) only after every refusal check passes (fix 03 §5: nothing
is written on any refusal path).

Every test drives `review.main([...])` — the CLI boundary — against a
throwaway git repo under tmp_path, never this repo's live ledger.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import yaml

from tools.harness import review

TASK_ID = "TASK-9998"
AGENT = "implementer-agent"
REVIEWER = "reviewer-agent"

# Comment-rich, hand-authored analysis (tier light: needs only
# why.statement, class, and >= 1 site). Quote styles, blank lines and
# comments are deliberate — the success test asserts they survive.
# Sequences sit at their parent key's indent (`- ` not indented under
# `evidence:`), which is the house layout every writer under
# tools/harness/ emits and every ledger record is stored in; the
# round-trip writer preserves content and comments, not a foreign
# indentation style (same as every fixture in test_record_preservation).
_ANALYSIS_TEXT = f"""# TASK-9998 analysis — hand-written header comment that MUST survive
id: {TASK_ID}
tier: light   # trailing comment on tier
kind: feature

why:
  # the motivation block
  statement: "double-quoted statement with a colon: inside"
  evidence:
  - 'single-quoted evidence line'
  reproduction:

class: >
  a folded block scalar naming the general pattern,
  not the instance

impact:
  sites:
  - path: src/pkg/a.py
    in_scope: true
  - path: src/pkg/b.py
    in_scope: false
    reason: "sibling deliberately deferred"
  contracts: []
  invariants_affected: []
  adrs: []
  sole_instance: false
  sole_instance_reason:

strategy:

reviewer_attestation:
  reviewer:
  head_sha:
  agreed:
  notes:

created_at: "2026-08-27T00:00:00Z"
updated_at: "2026-08-27T00:00:00Z"
"""


def _git(args: list[str], cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write_task(tasks_dir: Path, agent: str | None) -> Path:
    task_path = tasks_dir / f"{TASK_ID}.yaml"
    task = {
        "id": TASK_ID,
        "agent": agent,
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "updated_at": "1970-01-01T00:00:00Z",
    }
    task_path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
    return task_path


def _setup(
    tmp_path: Path,
    *,
    agent: str | None = AGENT,
    analysis_text: str | None = _ANALYSIS_TEXT,
) -> tuple[Path, Path, Path]:
    """Throwaway repo: one commit holding the task record and (unless
    `analysis_text` is None) the analysis file. Returns
    (repo, task_path, analysis_path)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_path = _write_task(tasks_dir, agent)
    analysis_path = tasks_dir / f"{TASK_ID}.analysis.yaml"
    if analysis_text is not None:
        analysis_path.write_text(analysis_text, encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "base: task record + analysis"], repo)
    return repo, task_path, analysis_path


def _main(argv: list[str]) -> int:
    """`review.main` with argparse's `SystemExit` folded into a plain
    return code, so every test asserts on a CODE (and on file bytes) —
    never on an exception type. That is what makes the RED of this file
    fail on an assertion rather than on SystemExit/AttributeError."""
    try:
        return review.main(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 1


def _attest_argv(repo: Path, *extra: str, reviewer: str = REVIEWER) -> list[str]:
    return [TASK_ID, "--attest-analysis", "--reviewer", reviewer, "--repo-root", str(repo), *extra]


_TOP_LEVEL_KEY_RE = re.compile(r"^([A-Za-z0-9_]+):")


def _without_top_level_blocks(text: str, keys: set[str]) -> str:
    """Drop the whole block of each named top-level key (from its `key:`
    line to the next column-0 key), leaving every other byte intact —
    the fix 07 preservation contract at top-level-key granularity."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    skipping = False
    for line in lines:
        m = _TOP_LEVEL_KEY_RE.match(line)
        if m:
            skipping = m.group(1) in keys
        if not skipping:
            out.append(line)
    return "".join(out)


# ---------------------------------------------------------------------------
# success paths
# ---------------------------------------------------------------------------


def test_attest_writes_attestation_bound_to_head_and_preserves_everything_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    head_sha = _git(["rev-parse", "HEAD"], repo)
    before = analysis_path.read_text(encoding="utf-8")

    rc = _main(_attest_argv(repo, "--notes", "sites enumerated match the grep"))
    out = capsys.readouterr()
    assert rc == 0, out.out + out.err

    after = analysis_path.read_text(encoding="utf-8")
    assert after != before
    doc = yaml.safe_load(after)
    assert doc["reviewer_attestation"] == {
        "reviewer": REVIEWER,
        "head_sha": head_sha,
        "agreed": True,
        "notes": "sites enumerated match the grep",
    }
    assert doc["updated_at"] != "2026-08-27T00:00:00Z"

    # fix 07: every byte OUTSIDE the two owned top-level keys survives —
    # header comment, trailing comment, quote styles, folded scalar,
    # blank-line grouping.
    owned = {"reviewer_attestation", "updated_at"}
    assert _without_top_level_blocks(after, owned) == _without_top_level_blocks(before, owned)
    assert "# TASK-9998 analysis — hand-written header comment that MUST survive" in after
    assert "tier: light   # trailing comment on tier" in after
    assert 'statement: "double-quoted statement with a colon: inside"' in after
    assert "class: >" in after


def test_attest_defaults_to_agreed_true_without_notes(tmp_path: Path) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    rc = _main(_attest_argv(repo))
    assert rc == 0
    doc = yaml.safe_load(analysis_path.read_text(encoding="utf-8"))
    assert doc["reviewer_attestation"]["agreed"] is True
    assert doc["reviewer_attestation"]["notes"] is None
    assert doc["reviewer_attestation"]["reviewer"] == REVIEWER


def test_explicit_agreed_flag_is_accepted(tmp_path: Path) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    rc = _main(_attest_argv(repo, "--agreed"))
    assert rc == 0
    doc = yaml.safe_load(analysis_path.read_text(encoding="utf-8"))
    assert doc["reviewer_attestation"]["agreed"] is True


def test_disagree_with_notes_writes_agreed_false(tmp_path: Path) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    rc = _main(_attest_argv(repo, "--disagree", "--notes", "site list misses src/pkg/c.py"))
    assert rc == 0
    doc = yaml.safe_load(analysis_path.read_text(encoding="utf-8"))
    assert doc["reviewer_attestation"]["agreed"] is False
    assert doc["reviewer_attestation"]["notes"] == "site list misses src/pkg/c.py"


def test_reattesting_an_already_attested_analysis_succeeds(tmp_path: Path) -> None:
    """Behavioural sibling of the lint handling: `analysis.py lint` reports
    ANY non-null attestation as `attestation.hand_written` (it cannot tell
    review.py's own prior write from a hand edit). The writer must not
    refuse its own previous output — otherwise a reviewer could never
    re-attest after the author revises the analysis, and every
    attestation would be immutable by accident."""
    repo, _task_path, analysis_path = _setup(tmp_path)
    assert _main(_attest_argv(repo, "--disagree", "--notes", "first pass: incomplete")) == 0
    rc = _main(_attest_argv(repo, "--agreed", "--notes", "second pass: fixed"))
    assert rc == 0
    doc = yaml.safe_load(analysis_path.read_text(encoding="utf-8"))
    assert doc["reviewer_attestation"]["agreed"] is True
    assert doc["reviewer_attestation"]["notes"] == "second pass: fixed"


# ---------------------------------------------------------------------------
# refusals — exit 1, message on stderr AND stdout, nothing written
# ---------------------------------------------------------------------------


def _assert_refused(
    rc: int, captured: pytest.CaptureFixture[str], analysis_path: Path, before: str, needle: str
) -> None:
    out = captured.readouterr()
    assert rc == 1, out.out + out.err
    assert needle in out.err, out.err
    assert needle in out.out, out.out
    assert "refuse" in out.err
    if analysis_path.exists():
        assert analysis_path.read_text(encoding="utf-8") == before, "a refusal must write nothing"


def test_refuses_self_attestation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path, agent="same-agent")
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo, reviewer="same-agent"))
    _assert_refused(rc, capsys, analysis_path, before, "self-review")


def test_refuses_self_attestation_after_whitespace_normalisation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """fix 14: `--reviewer "  same-agent  "` is still the implementer."""
    repo, _task_path, analysis_path = _setup(tmp_path, agent="same-agent")
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo, reviewer="  same-agent  "))
    _assert_refused(rc, capsys, analysis_path, before, "self-review")


def test_refuses_when_task_agent_is_unset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path, agent=None)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo))
    _assert_refused(rc, capsys, analysis_path, before, "agent is not set")


def test_refuses_when_analysis_file_is_missing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path, analysis_text=None)
    rc = _main(_attest_argv(repo))
    _assert_refused(rc, capsys, analysis_path, "", "no analysis file")
    assert not analysis_path.exists(), "a refusal must not create the file either"


def test_refuses_when_analysis_lints_dirty(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dirty = _ANALYSIS_TEXT.replace(
        "class: >\n  a folded block scalar naming the general pattern,\n  not the instance\n",
        "class: \"\"\n",
    )
    assert dirty != _ANALYSIS_TEXT
    repo, _task_path, analysis_path = _setup(tmp_path, analysis_text=dirty)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo))
    _assert_refused(rc, capsys, analysis_path, before, "empty_block")


def test_refuses_when_analysis_still_carries_placeholder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dirty = _ANALYSIS_TEXT.replace(
        'statement: "double-quoted statement with a colon: inside"',
        'statement: "PLACEHOLDER — root cause"',
    )
    repo, _task_path, analysis_path = _setup(tmp_path, analysis_text=dirty)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo))
    _assert_refused(rc, capsys, analysis_path, before, "placeholder_field")


def test_refuses_when_analysis_has_a_duplicate_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """fix 03 §5: a record that cannot be loaded faithfully is never
    written into."""
    dup = _ANALYSIS_TEXT + "kind: feature\n"
    repo, _task_path, analysis_path = _setup(tmp_path, analysis_text=dup)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo))
    _assert_refused(rc, capsys, analysis_path, before, "repeated")


def test_disagree_without_notes_refuses_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo, "--disagree"))
    _assert_refused(rc, capsys, analysis_path, before, "--notes")


def test_refuses_when_task_record_is_missing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, task_path, analysis_path = _setup(tmp_path)
    task_path.unlink()
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo))
    _assert_refused(rc, capsys, analysis_path, before, "no task file")


# ---------------------------------------------------------------------------
# mode exclusivity — argparse's own exit 2, with a MODE message (not
# "unrecognized arguments", which is what an unbuilt flag would produce)
# ---------------------------------------------------------------------------


def _assert_mode_error(rc: int, captured: pytest.CaptureFixture[str]) -> str:
    out = captured.readouterr()
    assert rc == 2, out.out + out.err
    assert "unrecognized arguments" not in out.err, out.err
    return out.err


@pytest.mark.parametrize(
    "extra",
    [
        ["--verdict", "pass"],
        ["--range", "a..b"],
        ["--verdict", "pass", "--range", "a..b"],
        ["--evidence", "looks fine"],
    ],
    ids=["verdict", "range", "verdict+range", "evidence"],
)
def test_attest_mode_refuses_verdict_mode_flags(
    extra: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo, *extra))
    err = _assert_mode_error(rc, capsys)
    assert "--attest-analysis" in err
    assert analysis_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    "extra",
    [["--agreed"], ["--disagree", "--notes", "n"], ["--notes", "n"]],
    ids=["agreed", "disagree+notes", "notes"],
)
def test_verdict_mode_refuses_attest_mode_flags(
    extra: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, task_path, _analysis_path = _setup(tmp_path)
    head = _git(["rev-parse", "HEAD"], repo)
    before = task_path.read_text(encoding="utf-8")
    rc = _main(
        [
            TASK_ID,
            "--verdict",
            "pass",
            "--range",
            f"{head}..{head}",
            "--reviewer",
            REVIEWER,
            "--repo-root",
            str(repo),
            *extra,
        ]
    )
    err = _assert_mode_error(rc, capsys)
    assert "--attest-analysis" in err
    assert task_path.read_text(encoding="utf-8") == before


def test_agreed_and_disagree_are_mutually_exclusive(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _task_path, analysis_path = _setup(tmp_path)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo, "--agreed", "--disagree", "--notes", "n"))
    err = _assert_mode_error(rc, capsys)
    assert "not allowed with" in err
    assert analysis_path.read_text(encoding="utf-8") == before


def test_attest_mode_refuses_blank_reviewer_at_argparse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """fix 14's `non_blank_id` guards `--reviewer` in BOTH modes."""
    repo, _task_path, analysis_path = _setup(tmp_path)
    before = analysis_path.read_text(encoding="utf-8")
    rc = _main(_attest_argv(repo, reviewer="   "))
    err = _assert_mode_error(rc, capsys)
    assert "non-empty, non-whitespace" in err
    assert analysis_path.read_text(encoding="utf-8") == before


def test_verdict_mode_still_requires_verdict_and_range(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression guard (passes before AND after this unit): relaxing
    `required=True` at the argparse level to make room for the second
    mode must not let a verdict-mode call through without `--verdict`
    or `--range`."""
    repo, _task_path, _analysis_path = _setup(tmp_path)
    rc = _main([TASK_ID, "--reviewer", REVIEWER, "--repo-root", str(repo)])
    out = capsys.readouterr()
    assert rc == 2, out.out + out.err
    assert "--verdict" in out.err
    rc = _main([TASK_ID, "--verdict", "pass", "--reviewer", REVIEWER, "--repo-root", str(repo)])
    out = capsys.readouterr()
    assert rc == 2, out.out + out.err
    assert "--range" in out.err
