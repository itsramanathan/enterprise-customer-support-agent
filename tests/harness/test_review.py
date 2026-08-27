"""review.py is the sole sanctioned writer of gates.agentic_loop. It must
refuse to record a verdict on: self-review (reviewer == implementer), a dirty
working tree, a range that doesn't end at current HEAD, or an unresolvable
range — and it must write every provenance field SCHEMA.yaml requires when it
does accept.

Uses a scripted, throwaway git repo under tmp_path so these tests never
depend on this repo's live state or its actual TASK-*.yaml files.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

import yaml

from tools.harness import review


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head_sha(cwd: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo(path: Path) -> str:
    """Init a repo with a base commit, then an 'implementation' commit.
    Returns the base commit's sha; the implementation commit is left as
    current HEAD."""
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.com"], path)
    _git(["config", "user.name", "Test"], path)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(["add", "."], path)
    _git(["commit", "-q", "-m", "base"], path)
    base_sha = _head_sha(path)

    (path / "feature.py").write_text("x = 1\n", encoding="utf-8")
    _git(["add", "."], path)
    _git(["commit", "-q", "-m", "implement feature"], path)
    return base_sha


def _write_task(tasks_dir: Path, task_id: str, agent: str | None) -> Path:
    task_path = tasks_dir / f"{task_id}.yaml"
    task = {
        "id": task_id,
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


def _setup(tmp_path, monkeypatch, agent: str | None = "implementer-agent"):
    repo = tmp_path / "repo"
    repo.mkdir()
    base_sha = _init_repo(repo)
    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9999"
    task_path = _write_task(tasks_dir, task_id, agent)
    # Commit the task file itself so the tree is clean for the happy-path
    # tests; the base/head shas returned above are unaffected (they were
    # captured before this commit).
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "add task file"], repo)

    monkeypatch.setattr(review, "REPO_ROOT", repo)
    monkeypatch.setattr(review, "TASKS_DIR", tasks_dir)
    return repo, task_path, task_id, base_sha


def test_refuses_self_review(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch, agent="same-agent")
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="same-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "self-review" in result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


def test_refuses_dirty_tree(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)
    (repo / "uncommitted.py").write_text("y = 2\n", encoding="utf-8")  # dirties the tree

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "not clean" in result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


def test_refuses_range_not_ending_at_head(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    stale_head = _head_sha(repo)
    # Land one more commit so `stale_head` is no longer current HEAD.
    (repo / "another.py").write_text("z = 3\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "one more"], repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{stale_head}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "current HEAD" in result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


def test_refuses_unresolvable_range(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..not-a-real-ref",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


def test_refuses_malformed_range(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}-{head_sha}",  # missing ".."
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False


def test_writes_every_provenance_field_on_accept(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="Read the diff; looks correct.",
    )

    assert result.ok is True
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    agentic = written["gates"]["agentic_loop"]

    assert agentic["status"] == "pass"
    assert agentic["base_sha"] == base_sha
    assert agentic["head_sha"] == head_sha
    assert agentic["tree_clean"] is True
    assert agentic["command"]
    assert agentic["evidence"] == "Read the diff; looks correct."
    assert agentic["evidence_digest"]
    assert agentic["diff_sha256"]
    assert agentic["reviewer"] == "reviewer-agent"
    assert agentic["implementer"] == "implementer-agent"
    assert agentic["ran_at"]
    assert written["updated_at"]


def test_diff_sha256_matches_real_diff(tmp_path, monkeypatch):
    import hashlib

    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    real_diff = subprocess.run(
        ["git", "diff", f"{base_sha}..{head_sha}"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    expected_digest = hashlib.sha256(real_diff.encode("utf-8")).hexdigest()

    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["diff_sha256"] == expected_digest


def test_fail_verdict_is_also_written(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="fail",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="found a bug",
    )

    assert result.ok is True
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "fail"


def test_cli_main_returns_nonzero_on_refusal(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch, agent="same-agent")
    head_sha = _head_sha(repo)

    rc = review.main(
        [task_id, "--verdict", "pass", "--range", f"{base_sha}..{head_sha}", "--reviewer", "same-agent"]
    )
    assert rc != 0


def test_cli_main_returns_zero_on_accept(tmp_path, monkeypatch):
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    rc = review.main(
        [
            task_id,
            "--verdict",
            "pass",
            "--range",
            f"{base_sha}..{head_sha}",
            "--reviewer",
            "reviewer-agent",
            "--evidence",
            "lgtm",
        ]
    )
    assert rc == 0


def test_refuses_when_task_agent_is_unset(tmp_path, monkeypatch):
    """The bug found by running the whole mechanism end to end: both
    TASK-0001 and TASK-0002 have `agent: null`, and review.py used to write
    `implementer: null` into the verdict it produced — a record its own
    validator (_gate_provenance.gate_is_valid_pass) then rejects, because it
    requires both reviewer and implementer to be set. Refusing up front,
    with an actionable message, is better than writing a verdict nothing
    can accept."""
    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch, agent=None)
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "agent is not set" in result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


ATTESTATION_ALLOWLIST = """\
version: 1
patterns:
  - '^\\.harness/tasks/TASK-\\d{4}\\.yaml$'
  - '^docs/dreams/[^/]+\\.md$'
"""


def _write_file(repo: Path, rel_path: str, content: str = "x\n") -> None:
    path = repo / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _write_task_with_commits(tasks_dir: Path, task_id: str, agent: str | None, commits: list[str]) -> Path:
    task_path = tasks_dir / f"{task_id}.yaml"
    task = {
        "id": task_id,
        "agent": agent,
        "gates": {
            "developer_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "agentic_loop": {"status": "pending", "evidence": None, "ran_at": None},
            "browser_qa": {"status": "pending", "evidence": None, "ran_at": None},
        },
        "commits": commits,
        "updated_at": "1970-01-01T00:00:00Z",
    }
    task_path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
    return task_path


def _setup_bounded_range(tmp_path, monkeypatch, *, record_commit: bool, dream_only: bool):
    """Builds: C0 (base) -> allowlist commit -> C1 (feature.py, "implementation")
    -> task record commit (commits=[C1] if record_commit else []) -> C2 (either
    docs/dreams/x.md only, or docs/dreams/x.md + src/x.py).

    Returns (repo, task_path, task_id, base_sha, c1_sha, c2_sha)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "base"], repo)
    base_sha = _head_sha(repo)

    _write_file(repo, ".harness/attestation-paths.yaml", ATTESTATION_ALLOWLIST)
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "add attestation allowlist"], repo)

    _write_file(repo, "feature.py", "x = 1\n")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "implement feature"], repo)
    c1_sha = _head_sha(repo)

    tasks_dir = repo / ".harness" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_id = "TASK-9999"
    commits = [c1_sha] if record_commit else []
    task_path = _write_task_with_commits(tasks_dir, task_id, "implementer-agent", commits)
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "add task file"], repo)

    _write_file(repo, "docs/dreams/x.md")
    if not dream_only:
        _write_file(repo, "src/x.py")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "post-implementation commit"], repo)
    c2_sha = _head_sha(repo)

    monkeypatch.setattr(review, "REPO_ROOT", repo)
    monkeypatch.setattr(review, "TASKS_DIR", tasks_dir)
    return repo, task_path, task_id, base_sha, c1_sha, c2_sha


def test_review_range_bound_to_commits_last_is_accepted_when_fresh(tmp_path, monkeypatch):
    """11: commits: [C1], HEAD = C2 (attestation-only commit on top) ->
    --range C0..C1 is accepted; the written head_sha is C1, not C2."""
    repo, task_path, task_id, base_sha, c1_sha, c2_sha = _setup_bounded_range(
        tmp_path, monkeypatch, record_commit=True, dream_only=True
    )

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{c1_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is True, result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["head_sha"] == c1_sha


def test_review_range_bound_to_commits_last_is_refused_when_not_fresh(tmp_path, monkeypatch):
    """12: same, but the commit after commits[-1] touches src/ too -> refused."""
    repo, task_path, task_id, base_sha, c1_sha, c2_sha = _setup_bounded_range(
        tmp_path, monkeypatch, record_commit=True, dream_only=False
    )

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{c1_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "not fresh" in result.message, result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


def test_review_range_refused_when_commits_is_empty(tmp_path, monkeypatch):
    """13: commits: [], --range C0..C1 with HEAD = C2 -> refused, message says
    to record implementation commits on the task first."""
    repo, task_path, task_id, base_sha, c1_sha, c2_sha = _setup_bounded_range(
        tmp_path, monkeypatch, record_commit=False, dream_only=True
    )

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{c1_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "record" in result.message and "commits" in result.message


def test_review_range_refused_when_head_is_neither_anchor(tmp_path, monkeypatch):
    """14: --range C0..Cx where Cx is neither current HEAD nor commits[-1]
    -> refused."""
    repo, task_path, task_id, base_sha, c1_sha, c2_sha = _setup_bounded_range(
        tmp_path, monkeypatch, record_commit=True, dream_only=True
    )

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{base_sha}",
        reviewer="reviewer-agent",
        evidence="lgtm",
    )

    assert result.ok is False
    assert "commits[-1]" in result.message, result.message
    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    assert written["gates"]["agentic_loop"]["status"] == "pending"


def test_end_to_end_review_output_is_accepted_by_gate_is_valid_pass(tmp_path, monkeypatch):
    """The seam that broke in production: two components tested in
    isolation (review.py asserts the fields it writes; provenance tests
    construct gate dicts by hand) never proved the OUTPUT of one satisfies
    the INPUT contract of the other. This runs review.py for real against a
    scripted repo, reads back exactly what it wrote, and feeds that through
    _gate_provenance.gate_is_valid_pass — the same function gate.py and
    check.py call — asserting it is accepted."""
    from tools.harness import _gate_provenance

    repo, task_path, task_id, base_sha = _setup(tmp_path, monkeypatch)
    head_sha = _head_sha(repo)

    result = review.write_verdict(
        task_id=task_id,
        verdict="pass",
        range_str=f"{base_sha}..{head_sha}",
        reviewer="reviewer-agent",
        evidence="Read the diff; looks correct.",
    )
    assert result.ok is True, result.message

    written = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    agentic_loop_gate = written["gates"]["agentic_loop"]

    ok, reason = _gate_provenance.gate_is_valid_pass("agentic_loop", agentic_loop_gate, head_sha, repo)
    assert ok is True, reason
