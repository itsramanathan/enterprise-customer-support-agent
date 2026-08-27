"""Fix 06 (docs/harness-fixes/06-retrieve-cli.md) — retrieve.py's command
interface actually parses the way its own module docstring, and
IMPLEMENTATION_LOOP.md, document it.

At HEAD before this fix: `main()` uses `add_subparsers(dest="command")`
with a `reconcile` subparser that declares positional `task_id`, AND the
parent parser declares the SAME positional `task_id` (`nargs="?"`).
argparse resolves `retrieve.py TASK-0002` by first trying to match
`TASK-0002` as a subcommand name, which fails ("invalid choice") — so only
the `--files` form of the four documented invocations actually works.

Every test here runs the real CLI via `subprocess.run([sys.executable,
"-m", "tools.harness.retrieve", ...])` against a throwaway git repo +
`.harness` fixture — the same path a human or another agent actually
takes, not `main()` called in-process (which would hide exactly the
argparse wiring bug this fix closes).
"""
from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tools.harness import retrieve as retrieve_module

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _init_scripted_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-q")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test")


def _run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tools.harness.retrieve", *args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
    )


def _build_fixture(tmp_path: Path) -> tuple[Path, Path, str, str]:
    """A throwaway git repo with two commits (base/head) and a matching
    TASK-0002 fixture whose predicted_files is empty (kept simple — the
    CLI-plumbing tests below only care that a run PARSES and EXITS
    correctly, not about retrieval scoring). Returns (repo, harness_dir,
    base_sha, head_sha)."""
    repo = tmp_path / "repo"
    _init_scripted_repo(repo)
    (repo / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "base")
    base_sha = _run_git(repo, "rev-parse", "HEAD")

    (repo / "docker-compose.yml").write_text("services: {changed: true}\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "touch compose")
    head_sha = _run_git(repo, "rev-parse", "HEAD")

    harness_dir = tmp_path / ".harness"
    _write_yaml(
        harness_dir / "tasks" / "TASK-0002.yaml",
        {
            "id": "TASK-0002",
            "title": "fixture task",
            "predicted_files": [],
            "contracts_touched": [],
        },
    )
    return repo, harness_dir, base_sha, head_sha


# --- happy paths, one per documented form -----------------------------------


def test_bare_task_id_form(tmp_path: Path) -> None:
    repo, harness_dir, _, _ = _build_fixture(tmp_path)
    result = _run_cli("TASK-0002", "--repo", str(repo), "--harness-dir", str(harness_dir))
    assert result.returncode == 0, result.stderr
    assert "TASK-0002" in result.stdout


def test_bare_digits_normalize_to_task_id(tmp_path: Path) -> None:
    repo, harness_dir, _, _ = _build_fixture(tmp_path)
    result = _run_cli("0002", "--repo", str(repo), "--harness-dir", str(harness_dir))
    assert result.returncode == 0, result.stderr
    assert "TASK-0002" in result.stdout


def test_files_form(tmp_path: Path) -> None:
    repo, harness_dir, _, _ = _build_fixture(tmp_path)
    result = _run_cli("--files", "docker-compose.yml", "--repo", str(repo), "--harness-dir", str(harness_dir))
    assert result.returncode == 0, result.stderr


def test_diff_form(tmp_path: Path) -> None:
    repo, harness_dir, base_sha, head_sha = _build_fixture(tmp_path)
    result = _run_cli(
        "TASK-0002", "--diff", f"{base_sha}..{head_sha}", "--repo", str(repo), "--harness-dir", str(harness_dir)
    )
    assert result.returncode == 0, result.stderr


def test_reconcile_form(tmp_path: Path) -> None:
    repo, harness_dir, base_sha, head_sha = _build_fixture(tmp_path)
    result = _run_cli(
        "reconcile", "TASK-0002", "--range", f"{base_sha}..{head_sha}",
        "--repo", str(repo), "--harness-dir", str(harness_dir),
    )
    assert result.returncode == 0, result.stderr
    on_disk = yaml.safe_load((harness_dir / "tasks" / "TASK-0002.yaml").read_text(encoding="utf-8"))
    assert "reconciliation" in on_disk


def test_reconcile_dry_run_writes_nothing(tmp_path: Path) -> None:
    repo, harness_dir, base_sha, head_sha = _build_fixture(tmp_path)
    task_path = harness_dir / "tasks" / "TASK-0002.yaml"
    before = task_path.read_bytes()

    result = _run_cli(
        "reconcile", "TASK-0002", "--range", f"{base_sha}..{head_sha}", "--dry-run",
        "--repo", str(repo), "--harness-dir", str(harness_dir),
    )

    assert result.returncode == 0, result.stderr
    after = task_path.read_bytes()
    assert before == after, "reconcile --dry-run must not modify the task file"
    on_disk = yaml.safe_load(after.decode("utf-8"))
    assert "reconciliation" not in on_disk


# --- error shapes -------------------------------------------------------------


def test_no_args_is_usage_error(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    result = _run_cli("--repo", str(tmp_path), "--harness-dir", str(harness_dir))
    assert result.returncode == 2, result.stdout
    assert "usage" in result.stderr.lower()


def test_absent_task_id_exits_one_and_names_the_searched_dir(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "tasks").mkdir(parents=True)
    result = _run_cli("TASK-9999", "--repo", str(tmp_path), "--harness-dir", str(harness_dir))
    assert result.returncode == 1, result.stdout
    assert "TASK-9999" in result.stderr
    assert str(harness_dir / "tasks") in result.stderr


def test_reconcile_absent_task_id_exits_one_cleanly_not_a_traceback(tmp_path: Path) -> None:
    """Fix 06b — deviation 5 from fix 06's report: a documented command form
    (`reconcile TASK-NNNN --range ...`) must never traceback for a
    well-shaped but nonexistent task id. Before this fix, `reconcile()`
    called `load_strict_file` directly and let the uncaught
    `FileNotFoundError` propagate all the way to the interpreter."""
    harness_dir = tmp_path / ".harness"
    (harness_dir / "tasks").mkdir(parents=True)
    result = _run_cli(
        "reconcile", "TASK-9999", "--range", "abc..def",
        "--repo", str(tmp_path), "--harness-dir", str(harness_dir),
    )
    assert result.returncode == 1, result.stdout
    assert "Traceback" not in result.stderr, f"reconcile tracebacked on an absent task:\n{result.stderr}"
    assert "TASK-9999" in result.stderr
    assert str(harness_dir / "tasks") in result.stderr


def test_reconcile_dry_run_absent_task_id_exits_one_cleanly_not_a_traceback(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    (harness_dir / "tasks").mkdir(parents=True)
    result = _run_cli(
        "reconcile", "TASK-9999", "--range", "abc..def", "--dry-run",
        "--repo", str(tmp_path), "--harness-dir", str(harness_dir),
    )
    assert result.returncode == 1, result.stdout
    assert "Traceback" not in result.stderr, f"reconcile --dry-run tracebacked on an absent task:\n{result.stderr}"
    assert "TASK-9999" in result.stderr
    assert str(harness_dir / "tasks") in result.stderr


def test_malformed_task_id_exits_two_and_names_expected_shape(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    result = _run_cli("NOTATASK", "--repo", str(tmp_path), "--harness-dir", str(harness_dir))
    assert result.returncode == 2, result.stdout
    assert "TASK-" in result.stderr


# --- help text ------------------------------------------------------------


def test_help_lists_all_four_documented_forms() -> None:
    result = _run_cli("--help")
    assert result.returncode == 0, result.stderr
    for form in (
        "python3 -m tools.harness.retrieve TASK-0002",
        "python3 -m tools.harness.retrieve --files docker-compose.yml",
        "python3 -m tools.harness.retrieve TASK-0002 --diff BASE..HEAD",
        "python3 -m tools.harness.retrieve reconcile TASK-0002 --range BASE..HEAD",
    ):
        assert form in result.stdout, f"--help output missing documented form: {form!r}"


def test_reconcile_help_exits_zero() -> None:
    result = _run_cli("reconcile", "--help")
    assert result.returncode == 0, result.stderr


# --- the meta-test: every invocation literally in the module docstring parses -----


def _docstring_commands() -> list[str]:
    doc = retrieve_module.__doc__ or ""
    return re.findall(r"^\s+(python3 -m tools\.harness\.retrieve\b.*)$", doc, re.MULTILINE)


def test_docstring_declares_the_four_expected_forms() -> None:
    """Anchor: if this drops below 4, the meta-test below silently checks
    fewer invocations than the design intends, and passes vacuously."""
    commands = _docstring_commands()
    assert len(commands) == 4, f"expected 4 documented invocations, found {len(commands)}: {commands}"


@pytest.mark.parametrize("raw_command", _docstring_commands())
def test_every_documented_invocation_parses_and_runs(raw_command: str, tmp_path: Path) -> None:
    repo, harness_dir, base_sha, head_sha = _build_fixture(tmp_path)
    tokens = shlex.split(raw_command)[3:]  # drop "python3 -m tools.harness.retrieve"
    substitutions = {"BASE..HEAD": f"{base_sha}..{head_sha}"}
    tokens = [substitutions.get(tok, tok) for tok in tokens]
    tokens += ["--repo", str(repo), "--harness-dir", str(harness_dir)]

    result = _run_cli(*tokens)

    assert result.returncode == 0, (
        f"documented invocation `{raw_command}` failed to parse/run "
        f"(substituted: {tokens}):\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
