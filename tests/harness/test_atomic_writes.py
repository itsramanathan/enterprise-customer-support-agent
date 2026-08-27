"""Fix 06 §2/§3 (docs/harness-fixes/06-retrieve-cli.md) — every YAML writer
under tools/harness/ lands its output atomically.

Before this fix, every writer (check.py, gate.py, retrieve.py, review.py,
risk.py, compile_experience.py) opened its target `path.open("w")` and
dumped straight into it — a crash mid-dump (disk full, killed process,
an exception raised by the data itself) truncates the file in place,
destroying whatever was there before with no way back. `_store.
write_yaml_atomic(path, data)` writes to a sibling temp file in the same
directory, fsyncs it, then `os.replace`s it over the target — the target
is either the OLD complete file or the NEW complete file, never a partial
one, and a crash before the replace leaves the original untouched.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tools.harness._store import write_yaml_atomic

TOOLS_HARNESS = Path(__file__).resolve().parents[2] / "tools" / "harness"


# --- §2: AST rule — no module but _store.py opens a .yaml-writing "w" ---------


def _find_write_mode_opens(tree: ast.Module) -> list[ast.Call]:
    """Every `<expr>.open("w", ...)` (or `'w'`) call — the shape every
    pre-fix writer used. Deliberately does not also flag `.write_text(...)`
    here; that pattern is covered by its own, separate scan below so a
    violation reads with the right vocabulary (compile_experience.py used
    `write_text`, not `.open("w")`, for the same defect)."""
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "open"):
            continue
        args = node.args + [kw.value for kw in node.keywords if kw.arg == "mode"]
        for arg in args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and "w" in arg.value:
                calls.append(node)
                break
    return calls


def _find_write_text_calls(tree: ast.Module) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "write_text":
            calls.append(node)
    return calls


def test_no_module_under_tools_harness_opens_a_file_for_writing_except_store() -> None:
    violations: list[str] = []
    for path in sorted(TOOLS_HARNESS.glob("*.py")):
        if path.name == "_store.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for call in _find_write_mode_opens(tree):
            violations.append(f"{path.relative_to(TOOLS_HARNESS.parent.parent)}:{call.lineno} .open(\"w\", ...)")
        for call in _find_write_text_calls(tree):
            violations.append(f"{path.relative_to(TOOLS_HARNESS.parent.parent)}:{call.lineno} .write_text(...)")

    assert not violations, (
        "direct write-mode file open(s) outside tools/harness/_store.py: " + "; ".join(violations) +
        " — route every YAML write through tools.harness._store.write_yaml_atomic"
    )


def test_store_py_itself_defines_write_yaml_atomic() -> None:
    """Sanity: the exemption must point at a real function, or the test
    above passes vacuously because nothing was ever excluded/checked."""
    assert callable(write_yaml_atomic)


# --- §2: write_yaml_atomic itself ---------------------------------------------


def test_write_yaml_atomic_writes_readable_yaml(tmp_path: Path) -> None:
    import yaml

    target = tmp_path / "out.yaml"
    write_yaml_atomic(target, {"a": 1, "b": [1, 2, 3]})

    assert target.exists()
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"a": 1, "b": [1, 2, 3]}


def test_write_yaml_atomic_leaves_no_tmp_file_behind_on_success(tmp_path: Path) -> None:
    target = tmp_path / "out.yaml"
    write_yaml_atomic(target, {"a": 1})

    leftovers = list(tmp_path.glob("*.tmp-*"))
    assert leftovers == [], f"temp file(s) left behind after a successful write: {leftovers}"


def test_write_yaml_atomic_forced_failure_leaves_no_tmp_file_and_original_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§3: a forced failure inside write_yaml_atomic (here: yaml.safe_dump
    itself raises) must not leave a `.tmp-*` file behind, and the original
    target — pre-populated with known-good content — must be byte-
    identical to what it was before the attempted write.

    Fix 07: the actual serializer inside write_yaml_atomic is now ruamel's
    YAML.dump (via dump_roundtrip), not yaml.safe_dump — patch that
    instead; forcing a failure INSIDE the dump call is the point of this
    test, not which library does the dumping."""
    from ruamel.yaml import YAML

    target = tmp_path / "out.yaml"
    target.write_text("original: true\n", encoding="utf-8")
    before = target.read_bytes()

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("forced failure")

    monkeypatch.setattr(YAML, "dump", _boom)

    with pytest.raises(RuntimeError, match="forced failure"):
        write_yaml_atomic(target, {"new": "data"})

    assert target.read_bytes() == before, "original file was modified despite a forced mid-write failure"
    leftovers = list(tmp_path.glob("*.tmp-*"))
    assert leftovers == [], f"temp file(s) left behind after a forced failure: {leftovers}"


def test_write_yaml_atomic_target_missing_before_write_stays_missing_on_forced_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ruamel.yaml import YAML

    target = tmp_path / "does_not_exist_yet.yaml"

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("forced failure")

    monkeypatch.setattr(YAML, "dump", _boom)

    with pytest.raises(RuntimeError):
        write_yaml_atomic(target, {"new": "data"})

    assert not target.exists()
    assert list(tmp_path.glob("*.tmp-*")) == []


# --- §3: reconcile() specifically, per the design's named acceptance test ------


def test_reconcile_forced_failure_leaves_task_file_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`reconcile()` computes the whole reconciliation block first, then
    writes once — an exception raised INSIDE the write (forced here) must
    leave the task file byte-identical to before the call, never a
    truncated or partially-written record."""
    import subprocess

    import yaml

    from tools.harness import retrieve

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
    (repo / "f.py").write_text("# x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (repo / "f.py").write_text("# y\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "change"], check=True)
    head_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()

    harness_dir = tmp_path / ".harness"
    task_path = harness_dir / "tasks" / "TASK-0001.yaml"
    task_path.parent.mkdir(parents=True)
    task_path.write_text(
        yaml.safe_dump({"id": "TASK-0001", "predicted_files": [], "contracts_touched": []}, sort_keys=False),
        encoding="utf-8",
    )
    before = task_path.read_bytes()

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("forced failure")

    # Fix 07: reconcile() now writes via dump_roundtrip (ruamel), not
    # yaml.safe_dump — see the sibling write_yaml_atomic tests above.
    from ruamel.yaml import YAML

    monkeypatch.setattr(YAML, "dump", _boom)

    with pytest.raises(RuntimeError):
        retrieve.reconcile(harness_dir, repo, "TASK-0001", f"{base_sha}..{head_sha}")

    assert task_path.read_bytes() == before
