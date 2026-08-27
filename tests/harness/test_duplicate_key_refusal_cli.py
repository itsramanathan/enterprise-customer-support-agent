"""Fix 03b (review of fix 03 — gap against §5, "tested per tool"): every
tool under `tools/harness/` that writes into a task/risk record must
refuse — through its REAL CLI entry point, not a monkeypatched internal
function — on a duplicate key, and must write NOTHING. Proven here for
`risk.py verify`, `gate.py`, `review.py`, and `compile_experience.py`:
subprocess the real `python3 -m tools.harness.<tool>` invocation, assert
non-zero exit, `refuse:` + file/line/key on stderr, the target file's
content hash UNCHANGED, and no `*.tmp*` sibling left behind.

`gate.py`/`review.py`/`compile_experience.py` could not be pointed at a
temp harness at all before this fix (no `--harness-dir`/`--repo-root` CLI
flag existed) — that absence is itself the defect fix03b closes; adding
the flag is GREEN-commit work, tested here.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tmp_siblings(directory: Path) -> list[Path]:
    return sorted(p for p in directory.glob("*.tmp*"))


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )


# --- risk.py verify: already parametrisable via a direct file path, no
# plumbing change needed. ----------------------------------------------------


def test_risk_verify_refuses_and_writes_nothing_on_duplicate_key(tmp_path: Path) -> None:
    risk_path = tmp_path / "TASK-9999.risk.yaml"
    risk_path.write_text(
        "task: TASK-9999\nsurfaces:\n  - id: atomicity\n    id: concurrency\n",
        encoding="utf-8",
    )
    before_hash = _sha256(risk_path)

    result = _run(["tools.harness.risk", "verify", str(risk_path), "--dry-run"])

    assert result.returncode != 0, result.stdout + result.stderr
    assert "refuse:" in result.stderr
    assert str(risk_path) in result.stderr
    assert "'id'" in result.stderr or '"id"' in result.stderr

    assert _sha256(risk_path) == before_hash
    assert _tmp_siblings(tmp_path) == []


# --- gate.py, review.py, compile_experience.py: needed a --harness-dir/
# --repo-root flag added (the defect fix03b closes) to be pointed at a
# fixture at all. ------------------------------------------------------------


def _write_duplicate_keyed_task(tasks_dir: Path, task_id: str) -> Path:
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_path = tasks_dir / f"{task_id}.yaml"
    task_path.write_text(
        f"id: {task_id}\nagent: implementer-agent\nstatus: gated\n"
        "gates:\n  developer_loop:\n    status: pending\n"
        "  agentic_loop:\n    status: pending\n"
        "  browser_qa:\n    status: pending\n"
        "commits: []\nupdated_at: '1970-01-01T00:00:00Z'\nupdated_at: '1970-01-01T00:00:01Z'\n",
        encoding="utf-8",
    )
    return task_path


def test_compile_experience_refuses_and_writes_nothing_on_duplicate_key(tmp_path: Path) -> None:
    harness_dir = tmp_path / ".harness"
    task_path = _write_duplicate_keyed_task(harness_dir / "tasks", "TASK-9999")
    before_hash = _sha256(task_path)
    candidates_dir = harness_dir / "learned" / "_candidates"

    result = _run(["tools.harness.compile_experience", "TASK-9999", "--harness-dir", str(harness_dir)])

    assert result.returncode != 0, result.stdout + result.stderr
    assert "refuse:" in result.stderr
    assert str(task_path) in result.stderr
    assert "'updated_at'" in result.stderr or '"updated_at"' in result.stderr

    assert _sha256(task_path) == before_hash
    assert not candidates_dir.exists() or list(candidates_dir.glob("EXP-*.yaml")) == []
    assert _tmp_siblings(harness_dir / "tasks") == []


def test_review_refuses_and_writes_nothing_on_duplicate_key(tmp_path: Path) -> None:
    task_path = _write_duplicate_keyed_task(tmp_path / ".harness" / "tasks", "TASK-9999")
    before_hash = _sha256(task_path)

    result = _run(
        [
            "tools.harness.review",
            "TASK-9999",
            "--verdict",
            "pass",
            "--range",
            "a..b",
            "--reviewer",
            "reviewer-agent",
            "--repo-root",
            str(tmp_path),
        ]
    )

    assert result.returncode != 0, result.stdout + result.stderr
    assert "refuse:" in result.stderr
    assert str(task_path) in result.stderr

    assert _sha256(task_path) == before_hash
    assert _tmp_siblings(tmp_path / ".harness" / "tasks") == []


def test_gate_refuses_and_writes_nothing_on_duplicate_key(tmp_path: Path) -> None:
    """Slower than the others (the real developer_loop/browser_qa gates run
    against THIS repo's actual code before gate.py reaches the point where
    it loads — and finds the duplicate key in — the task record; a fixture
    harness relocates the LEDGER, not the codebase being gated)."""
    harness_dir = tmp_path / ".harness"
    task_path = _write_duplicate_keyed_task(harness_dir / "tasks", "TASK-9999")
    before_hash = _sha256(task_path)

    result = _run(["tools.harness.gate", "TASK-9999", "--harness-dir", str(harness_dir)], cwd=REPO_ROOT)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "refuse:" in result.stderr
    assert str(task_path) in result.stderr

    assert _sha256(task_path) == before_hash
    assert _tmp_siblings(harness_dir / "tasks") == []
