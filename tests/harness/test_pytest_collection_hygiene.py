"""Fix 13b (docs/harness-fixes/13-task-0005-proofs.md follow-up, from
review): a stray `pytest-of-<user>/` or `tmp*/` directory at the repo root
— leftover from pytest's own basetemp fallback, or from an ad-hoc `mktemp
-d` shell invocation left uncleaned — breaks `python3 -m pytest`'s
COLLECTION for the whole repo, not just the test that leaked it. pytest's
default recursion walks every directory it finds, and a leftover fixture
file inside one of these (e.g. `pytest-of-x/pytest-N/test_something0/
test_planted.py`, itself a copy of a synthetic RED-case fixture some other
test wrote to a `tmp_path`) gets collected as a real test file — if it has
a broken import (as a synthetic fixture written for a RED case often
does), collection itself errors out for the ENTIRE run, not just that one
file.

This recurred twice across fix12b and fix13's own sessions this repo — a
real, recurring defect, not a one-off. `norecursedirs` is the mechanism
pytest itself offers to keep collection from ever walking into these
directories at all, independent of whether they get cleaned up.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_a_planted_pytest_of_directory_at_repo_root_does_not_break_collection() -> None:
    """Plants a `pytest-of-x/sub/test_planted.py` with a broken import
    directly under the repo root (mirroring the exact shape pytest's own
    basetemp fallback produces), runs `pytest --collect-only -q` from the
    repo root, and asserts collection still succeeds — cleans up in a
    `finally` regardless of outcome, so a failure here never leaves its
    own planted directory behind to break the NEXT run.
    """
    planted_root = REPO_ROOT / "pytest-of-hygienetest"
    planted_sub = planted_root / "pytest-0" / "test_something0"
    planted_file = planted_sub / "test_planted.py"

    try:
        planted_sub.mkdir(parents=True, exist_ok=True)
        planted_file.write_text(
            "import this_module_does_not_exist_anywhere\n\n"
            "def test_planted() -> None:\n"
            "    assert True\n"
        )

        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )

        assert result.returncode == 0, (
            "a planted pytest-of-*/ directory at the repo root broke collection for the WHOLE "
            f"repo, not just the planted file — this is the exact class of failure that has hit "
            f"this repo's sessions twice already (fix12b, fix13). stdout tail:\n"
            f"{result.stdout[-2000:]}\nstderr tail:\n{result.stderr[-1000:]}"
        )
    finally:
        import shutil

        shutil.rmtree(planted_root, ignore_errors=True)
