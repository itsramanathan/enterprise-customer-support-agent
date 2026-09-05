"""Fix 16 U7 (docs/harness-fixes/16-analysis-before-change.md §5) —
`check_analysis_defects`: a `kind: defect` analysis's `why.reproduction`
is a RED test nodeid, and that nodeid must be REAL — the file must exist
at a RED-classified commit of the task and define `def <test_name>` — or
the record is blocking `analysis.reproduction_missing`. A defect task
declared at `tier: light` is blocking `analysis.tier_understated`
(defects are unconditionally full-tier).

"RED-classified" is derived from this repo's own commit history (there was
no prior classifier to reuse — see the module docstring of the helper):
the subject reads `RED` at the start, after an optional conventional
prefix (`harness(TASK-0006-A): RED — …`, `test(frontend): RED — …`). A
task may carry several RED commits (TASK-0006 has three); the nodeid must
resolve at at least one of them.

Static check only: the file content is read with `git show <sha>:<path>`
— check.py never executes the reproduction.

Uses the same throwaway-git-repo fixture style as
test_check_commit_anchors.py; never touches the real ledger.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from tools.harness import check


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head_sha(cwd: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)


def _commit_all(path: Path, message: str) -> str:
    _git(["add", "-A", "."], path)
    _git(["commit", "-q", "--allow-empty", "-m", message], path)
    return _head_sha(path)


def _write(repo: Path, rel: str, content: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


TASK = "TASK-9001"
REPRO_FILE = "tests/test_repro.py"
REPRO = f"{REPRO_FILE}::test_the_defect_reproduces"


def _analysis(*, kind: str = "defect", tier: str = "full", reproduction: str | None = REPRO) -> dict:
    return {
        "id": TASK,
        "tier": tier,
        "kind": kind,
        "why": {"statement": "the root cause", "evidence": ["docs/x.md"], "reproduction": reproduction},
        "class": "the class",
        "impact": {
            "sites": [{"path": "src/a.py", "role": "primary", "in_scope": True}],
            "contracts": [],
            "invariants_affected": [],
            "adrs": ["ADR-0001"],
            "sole_instance": False,
            "sole_instance_reason": None,
        },
        "strategy": "close the class",
        "reviewer_attestation": {"reviewer": None, "head_sha": None, "agreed": None, "notes": None},
    }


def _task(commits: list[str], **overrides) -> dict:
    task = {"id": TASK, "status": "complete", "commits": commits}
    task.update(overrides)
    return task


def _repo_with_red_green(
    tmp_path: Path,
    *,
    red_subject: str = f"harness({TASK}): RED — the defect reproduces",
    red_test_name: str = "test_the_defect_reproduces",
) -> tuple[Path, str, str]:
    """A throwaway repo: seed → RED commit (adds the reproduction test) →
    GREEN commit (touches src). Returns (repo, red_sha, green_sha)."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    _write(repo, "README.md", "seed\n")
    _commit_all(repo, "seed")
    _write(repo, REPRO_FILE, f"def {red_test_name}():\n    assert False\n")
    red = _commit_all(repo, red_subject)
    _write(repo, "src/a.py", "x = 1\n")
    green = _commit_all(repo, f"harness({TASK}): GREEN — fixed")
    return repo, red, green


def _harness(tmp_path: Path, task: dict, analysis: dict | None) -> Path:
    harness_dir = tmp_path / ".harness"
    _write_yaml(harness_dir / "tasks" / f"{TASK}.yaml", task)
    if analysis is not None:
        _write_yaml(harness_dir / "tasks" / f"{TASK}.analysis.yaml", analysis)
    return harness_dir


def _run(harness_dir: Path, repo: Path) -> list[check.Finding]:
    tasks = [yaml.safe_load((harness_dir / "tasks" / f"{TASK}.yaml").read_text(encoding="utf-8"))]
    return check.check_analysis_defects(tasks, harness_dir, repo_root=repo)


def _run_tier(harness_dir: Path, repo: Path) -> list[check.Finding]:
    """`analysis.tier_understated` has ONE emitter since batch integration
    R-B (this rule used to emit the defect case itself)."""
    tasks = [yaml.safe_load((harness_dir / "tasks" / f"{TASK}.yaml").read_text(encoding="utf-8"))]
    return check.check_analysis_tier_understated(tasks, harness_dir, repo_root=repo)


# The finding ids THIS rule (check_analysis_defects) emits — the run_all tests
# below filter on them because sibling fix-16 rules (S2/S3/S5) also judge the
# same analysis file.
_S6_IDS = frozenset({"analysis.reproduction_missing", "analysis.tier_understated"})

def _ids(findings: list[check.Finding]) -> list[str]:
    return [f.check_id for f in findings]


# --- reproduction resolves ---------------------------------------------------


def test_defect_whose_reproduction_resolves_at_its_red_commit_is_clean(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    assert _run(harness_dir, repo) == []


def test_blank_reproduction_is_blocking(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(reproduction="   "))
    findings = _run(harness_dir, repo)
    assert [(f.check_id, f.blocking, f.record) for f in findings] == [
        ("analysis.reproduction_missing", True, TASK)
    ]
    assert "why.reproduction" in findings[0].message


def test_absent_reproduction_is_blocking(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(reproduction=None))
    assert _ids(_run(harness_dir, repo)) == ["analysis.reproduction_missing"]


def test_nodeid_whose_def_is_absent_at_the_red_sha_is_blocking_and_names_the_sha(tmp_path: Path) -> None:
    """The exact TASK-0007 shape found in the real ledger: the file exists
    at RED but defines a DIFFERENTLY named test — the recorded nodeid was
    never a real test at any commit."""
    repo, red, green = _repo_with_red_green(tmp_path, red_test_name="test_the_defect_reproduces_defaulting")
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    findings = _run(harness_dir, repo)
    assert _ids(findings) == ["analysis.reproduction_missing"]
    assert findings[0].blocking
    assert red[:12] in findings[0].message
    assert "test_the_defect_reproduces" in findings[0].message


def test_def_that_appears_only_at_green_does_not_resolve(tmp_path: Path) -> None:
    """A reproduction written in the same commit as the fix is not a RED
    reproduction — the def must exist at a RED-classified sha, not merely
    somewhere in the task's range."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    _write(repo, "README.md", "seed\n")
    _commit_all(repo, "seed")
    _write(repo, "tests/test_other.py", "def test_other():\n    assert True\n")
    red = _commit_all(repo, f"harness({TASK}): RED — something else")
    _write(repo, REPRO_FILE, "def test_the_defect_reproduces():\n    assert True\n")
    _write(repo, "src/a.py", "x = 1\n")
    green = _commit_all(repo, f"harness({TASK}): GREEN — fix + test together")
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    assert _ids(_run(harness_dir, repo)) == ["analysis.reproduction_missing"]


def test_file_missing_at_the_red_sha_is_blocking(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(
        tmp_path, _task([red, green]), _analysis(reproduction="tests/test_nowhere.py::test_x")
    )
    findings = _run(harness_dir, repo)
    assert _ids(findings) == ["analysis.reproduction_missing"]
    assert "tests/test_nowhere.py" in findings[0].message


def test_no_red_classified_commit_is_blocking(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path, red_subject=f"harness({TASK}): add a test")
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    findings = _run(harness_dir, repo)
    assert _ids(findings) == ["analysis.reproduction_missing"]
    assert "no RED" in findings[0].message


def test_reproduction_resolving_at_a_later_red_commit_is_clean(tmp_path: Path) -> None:
    """TASK-0006's real shape: three RED/GREEN pairs, the recorded
    reproduction lives in the THIRD RED. Any RED-classified commit of the
    task is a valid anchor — 'the' RED sha is not well-defined for a
    multi-slice task."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    _write(repo, "README.md", "seed\n")
    _commit_all(repo, "seed")
    _write(repo, "tests/test_a.py", "def test_a():\n    assert False\n")
    red_a = _commit_all(repo, f"harness({TASK}-A): RED — slice a")
    _write(repo, "src/a.py", "x = 1\n")
    green_a = _commit_all(repo, f"harness({TASK}-A): GREEN — slice a")
    _write(repo, REPRO_FILE, "def test_the_defect_reproduces():\n    assert False\n")
    red_b = _commit_all(repo, f"harness({TASK}-B): RED — slice b")
    _write(repo, "src/b.py", "y = 1\n")
    green_b = _commit_all(repo, f"harness({TASK}-B): GREEN — slice b")
    harness_dir = _harness(tmp_path, _task([red_a, green_a, red_b, green_b]), _analysis())
    assert _run(harness_dir, repo) == []


def test_conventional_prefix_before_red_is_classified_red(tmp_path: Path) -> None:
    """TASK-0009's real subject shape: `test(frontend): RED — …`."""
    repo, red, green = _repo_with_red_green(
        tmp_path, red_subject=f"test(frontend): RED — literal classnames ({TASK}/P2-038)"
    )
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    assert _run(harness_dir, repo) == []


def test_red_mentioned_mid_subject_is_not_classified_red(tmp_path: Path) -> None:
    """`GREEN — fixes the RED case` must not be mistaken for a RED commit:
    RED is an anchor only at the start of the (prefix-stripped) subject."""
    repo, red, green = _repo_with_red_green(
        tmp_path, red_subject=f"harness({TASK}): GREEN — makes the RED test pass"
    )
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    assert _ids(_run(harness_dir, repo)) == ["analysis.reproduction_missing"]


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("RED — bare", True),
        ("RED: bare with colon", True),
        (f"harness({TASK}): RED — conventional", True),
        (f"harness({TASK}-A): RED — sliced scope", True),
        ("test(frontend): RED — typed prefix", True),
        ("harness(fix04): RED — commit anchors", True),
        (f"harness({TASK}): GREEN — fixes the RED test", False),
        ("REDIRECT the flow", False),
        ("harness: REDO", False),
        ("chore: tidy", False),
        ("", False),
    ],
)
def test_is_red_subject_classification_table(subject: str, expected: bool) -> None:
    assert check._is_red_subject(subject) is expected


def test_parametrized_and_class_nodeids_resolve_by_test_name(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    _write(repo, "README.md", "seed\n")
    _commit_all(repo, "seed")
    _write(
        repo,
        REPRO_FILE,
        "class TestGroup:\n    def test_in_class(self):\n        assert False\n\n"
        "async def test_param(x):\n    assert False\n",
    )
    red = _commit_all(repo, f"harness({TASK}): RED — two shapes")
    _write(repo, "src/a.py", "x = 1\n")
    green = _commit_all(repo, f"harness({TASK}): GREEN — fixed")
    for nodeid in (f"{REPRO_FILE}::TestGroup::test_in_class", f"{REPRO_FILE}::test_param[a-b]"):
        harness_dir = _harness(tmp_path, _task([red, green]), _analysis(reproduction=nodeid))
        assert _run(harness_dir, repo) == [], nodeid


def test_nodeid_without_a_test_segment_is_blocking(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(reproduction=REPRO_FILE))
    findings = _run(harness_dir, repo)
    assert _ids(findings) == ["analysis.reproduction_missing"]
    assert "::" in findings[0].message


def test_task_with_no_commits_yet_checks_only_the_field(tmp_path: Path) -> None:
    """A proposed defect task has nothing to resolve against — the blank
    check still applies, the resolution check waits for commits."""
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([], status="proposed"), _analysis())
    assert _run(harness_dir, repo) == []
    harness_dir = _harness(tmp_path, _task([], status="proposed"), _analysis(reproduction=None))
    assert _ids(_run(harness_dir, repo)) == ["analysis.reproduction_missing"]


# --- scope -------------------------------------------------------------------


def test_non_defect_kind_is_not_checked(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path, red_subject="feat: no red here")
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(kind="feature", reproduction=None))
    assert _run(harness_dir, repo) == []


def test_task_without_an_analysis_file_is_not_checked(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), None)
    assert _run(harness_dir, repo) == []


# --- tier forced to full for defects --------------------------------------------


def test_defect_declared_light_on_the_task_record_is_tier_understated(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green], tier="light"), _analysis())
    findings = _run_tier(harness_dir, repo)
    assert [(f.check_id, f.blocking, f.record) for f in findings] == [
        ("analysis.tier_understated", True, TASK)
    ]
    assert "defect" in findings[0].message
    assert _run(harness_dir, repo) == []  # the reproduction rule itself has nothing to say


def test_defect_declared_light_only_in_the_analysis_is_tier_understated(tmp_path: Path) -> None:
    """The task record carries no `tier` (S3's field, default full) — the
    analysis's own `tier` is the effective declaration then."""
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(tier="light"))
    assert _ids(_run_tier(harness_dir, repo)) == ["analysis.tier_understated"]


def test_task_record_tier_full_overrides_a_light_analysis_tier(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green], tier="full"), _analysis(tier="light"))
    assert _run_tier(harness_dir, repo) == []
    assert _run(harness_dir, repo) == []


def test_predates_disposition_silences_tier_understated_but_not_reproduction(tmp_path: Path) -> None:
    """`analysis_disposition.kind: predates` (S3) grandfathers the
    attestation-timing rules; the reproduction nodeid is a static fact
    about the commits and stays checked."""
    repo, red, green = _repo_with_red_green(tmp_path, red_test_name="test_something_else")
    disposition = {"kind": "predates", "reason": "landed before fix16"}
    harness_dir = _harness(
        tmp_path, _task([red, green], tier="light", analysis_disposition=disposition), _analysis()
    )
    assert _ids(_run(harness_dir, repo)) == ["analysis.reproduction_missing"]
    assert _run_tier(harness_dir, repo) == []


# --- wiring ------------------------------------------------------------------


def test_run_all_registers_check_analysis_defects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Behavioural proof that run_all actually calls the check: replace it
    with a sentinel-emitting stub and assert the sentinel surfaces in
    run_all's output on a minimal fixture ledger."""
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", {"vocabularies": {"status": ["complete"], "gate_status": ["pass"]}})
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    sentinel = check.Finding(True, "analysis.reproduction_missing", TASK, "sentinel")
    calls: list[tuple] = []

    def stub(tasks, harness_dir_arg, *, repo_root):
        calls.append((tuple(t["id"] for t in tasks), harness_dir_arg, repo_root))
        return [sentinel]

    monkeypatch.setattr(check, "check_analysis_defects", stub)
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    assert sentinel in findings
    assert calls == [((TASK,), harness_dir, repo)]


# --- malformed analysis content never crashes the check --------------------------
#
# load_ledger's contract (check.py `record.unparseable`, fix 03 §3/§6) is that
# unparseable ledger content is a FINDING, never a traceback. This check
# re-reads the same file and must honour that contract; and a `why:` that is
# not a mapping is a shape defect in the record, not a reason to abort run_all.


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _fixture_ledger(tmp_path: Path, analysis_text: str) -> tuple[Path, Path]:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), None)
    _write_text(harness_dir / "tasks" / f"{TASK}.analysis.yaml", analysis_text)
    _write_yaml(harness_dir / "tasks" / "SCHEMA.yaml", {"vocabularies": {"status": ["complete"], "gate_status": ["pass"]}})
    _write_yaml(harness_dir / "kickoff.yaml", {"project": "fixture", "phases": []})
    return harness_dir, repo


def test_run_all_survives_a_yaml_parser_error_in_the_analysis_file(tmp_path: Path) -> None:
    harness_dir, repo = _fixture_ledger(tmp_path, "kind: defect\nwhy: [\n")
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    ids = _ids(findings)
    assert "record.unparseable" in ids  # load_ledger reported it ...
    # ... and THIS rule judged nothing from it. A sibling fix-16 rule (S3's
    # non-blocking analysis.unaddressable on this fixture's out-of-repo
    # harness dir) legitimately still speaks about the task — not what this
    # test guards. S2's "no analysis file" does NOT fire here: since
    # integration R-E an on-disk file that failed to load is load_ledger's
    # record.unparseable, not a second "no analysis file" line.
    assert not any(i in _S6_IDS for i in ids), ids


def test_run_all_survives_a_non_mapping_why_in_the_analysis_file(tmp_path: Path) -> None:
    harness_dir, repo = _fixture_ledger(tmp_path, "kind: defect\ntier: full\nwhy: just a string\n")
    findings = check.run_all(harness_dir, write=False, repo_root=repo, doc_pointers=())
    # Only this rule's ids: S2 (analysis.incomplete per lint finding) and S5
    # (analysis.malformed) correctly report the same non-mapping `why` too.
    mine = [f for f in findings if f.check_id in _S6_IDS]
    assert [(f.check_id, f.blocking, f.record) for f in mine] == [
        ("analysis.reproduction_missing", True, TASK)
    ]
    assert "mapping" in mine[0].message


def test_list_valued_why_is_a_reproduction_missing_finding_not_a_crash(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), None)
    _write_text(harness_dir / "tasks" / f"{TASK}.analysis.yaml", "kind: defect\ntier: full\nwhy: [a]\n")
    assert _ids(_run(harness_dir, repo)) == ["analysis.reproduction_missing"]


# --- hardening: exotic-but-legal nodeids, non-UTF-8 history, tier case -----------


def test_parametrize_id_containing_double_colon_still_resolves(tmp_path: Path) -> None:
    """`test_ok[a::b]` is a legal pytest nodeid; the param suffix must be
    stripped BEFORE the `::` split, or the function name resolves to `b]`
    and a real reproduction is reported missing (false blocking)."""
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(reproduction=f"{REPRO}[a::b]"))
    assert _run(harness_dir, repo) == []


def test_non_utf8_bytes_in_the_reproduction_file_do_not_crash_resolution(tmp_path: Path) -> None:
    """`git show` output is piped through _run_shell(text=True); a stray
    latin-1 byte in the file at the RED sha must not surface as a
    UnicodeDecodeError traceback — the def is still there."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    _write(repo, "README.md", "seed\n")
    _commit_all(repo, "seed")
    path = repo / REPRO_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"# caf\xe9\ndef test_the_defect_reproduces():\n    assert False\n")
    red = _commit_all(repo, f"harness({TASK}): RED — the defect reproduces")
    _write(repo, "src/a.py", "x = 1\n")
    green = _commit_all(repo, f"harness({TASK}): GREEN — fixed")
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis())
    assert _run(harness_dir, repo) == []


def test_tier_comparison_is_case_insensitive(tmp_path: Path) -> None:
    repo, red, green = _repo_with_red_green(tmp_path)
    harness_dir = _harness(tmp_path, _task([red, green]), _analysis(tier="Light"))
    assert _ids(_run_tier(harness_dir, repo)) == ["analysis.tier_understated"]
