"""Read-only loaders over `.harness/` (design.md §1).

Only readers from `tools.harness._store` are imported here — `load_yaml`,
`load_tasks`, `load_invariants`, `load_experiences`. No writer
(`write_yaml_atomic`, `write_text_atomic`, `dump_roundtrip`) is imported
anywhere under `tools/controlplane/`, and `tests/controlplane/test_no_writes.py`
enforces that by grep as well as by observing `.harness/` mtimes across a real
snapshot.

A corrupt or unreadable record becomes an entry in `errors` rather than an
exception: one bad file must not blank the whole dashboard, and "this record
could not be read, here is why" is a more honest display than a silently
shorter task list.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.harness._store import load_experiences, load_invariants, load_yaml

FACTORY_CONFIG_REL = Path(".harness") / "factory.yaml"


@dataclass(frozen=True)
class WorktreeConfig:
    """One `worktrees:` entry under a project in `.harness/factory.yaml`.

    `path` is resolved against the project's `root` (matching how `root`
    itself is resolved against factory.yaml's owning repo) — a worktree is
    conventionally a sibling checkout, and `worktrees: [{path: ../wt/X}]`
    reads naturally as "relative to this project".
    """

    path: Path
    branch: str


@dataclass(frozen=True)
class ProjectConfig:
    """One entry from `.harness/factory.yaml`, with paths already resolved."""

    project_id: str
    name: str
    root: Path
    default_branch: str
    harness_dir: Path
    worktrees: tuple[WorktreeConfig, ...] = ()


@dataclass(frozen=True)
class FactoryConfig:
    projects: tuple[ProjectConfig, ...]
    source: str
    notes: tuple[str, ...] = ()


def load_factory_config(repo_root: Path) -> FactoryConfig:
    """Load `.harness/factory.yaml`, or fall back to single-project mode.

    `root` in that file is documented as relative to factory.yaml. Taken
    literally that would resolve against `.harness/`, making `root: .` mean
    `.harness/.harness` — so it is resolved against the repository that OWNS
    the `.harness` directory (`factory.yaml.parent.parent`), which is what
    `root: .` plainly intends. Stated here because it is an interpretation,
    not a reading.
    """
    repo_root = repo_root.resolve()
    config_path = repo_root / FACTORY_CONFIG_REL
    if not config_path.exists():
        return FactoryConfig(
            projects=(
                ProjectConfig(
                    project_id=repo_root.name,
                    name=repo_root.name,
                    root=repo_root,
                    default_branch="main",
                    harness_dir=repo_root / ".harness",
                ),
            ),
            source="derived",
            notes=(
                f"factory.yaml absent — single-project mode, id derived from "
                f"basename({repo_root.name})",
            ),
        )

    notes: list[str] = []
    try:
        raw = load_yaml(config_path)
    except Exception as exc:  # noqa: BLE001 — every failure mode is a note, not a crash
        return FactoryConfig(
            projects=(
                ProjectConfig(
                    project_id=repo_root.name,
                    name=repo_root.name,
                    root=repo_root,
                    default_branch="main",
                    harness_dir=repo_root / ".harness",
                ),
            ),
            source="derived",
            notes=(f"factory.yaml is unreadable ({exc}) — single-project mode",),
        )

    if raw.get("version") != 1:
        notes.append(f"factory.yaml version={raw.get('version')!r} (expected 1) — read anyway")

    base = config_path.parent.parent
    projects: list[ProjectConfig] = []
    entries = raw.get("projects")
    if not isinstance(entries, list):
        notes.append("factory.yaml `projects` is missing or not a list — single-project mode")
        entries = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id"):
            notes.append(f"factory.yaml entry ignored (no `id`): {entry!r}")
            continue
        root = (base / str(entry.get("root", "."))).resolve()
        ledger_rel = str(entry.get("ledger", ".harness"))
        worktrees: list[WorktreeConfig] = []
        raw_worktrees = entry.get("worktrees")
        if isinstance(raw_worktrees, list):
            for w in raw_worktrees:
                if not isinstance(w, dict) or not w.get("path"):
                    notes.append(f"factory.yaml worktree entry ignored (no `path`): {w!r}")
                    continue
                worktrees.append(
                    WorktreeConfig(
                        path=(root / str(w["path"])).resolve(),
                        branch=str(w.get("branch", "")),
                    )
                )
        elif raw_worktrees is not None:
            notes.append("factory.yaml `worktrees` is present but not a list — ignored")
        projects.append(
            ProjectConfig(
                project_id=str(entry["id"]),
                name=str(entry.get("name", entry["id"])),
                root=root,
                default_branch=str(entry.get("default_branch", "main")),
                harness_dir=(root / ledger_rel).resolve(),
                worktrees=tuple(worktrees),
            )
        )

    if not projects:
        projects.append(
            ProjectConfig(
                project_id=repo_root.name,
                name=repo_root.name,
                root=repo_root,
                default_branch="main",
                harness_dir=repo_root / ".harness",
            )
        )

    return FactoryConfig(projects=tuple(projects), source=str(config_path), notes=tuple(notes))


@dataclass(frozen=True)
class LedgerData:
    """Everything one project's `.harness/` holds, already parsed."""

    tasks: tuple[dict[str, Any], ...] = ()
    risks: dict[str, dict[str, Any]] = field(default_factory=dict)
    analyses: dict[str, dict[str, Any]] = field(default_factory=dict)
    invariants: tuple[dict[str, Any], ...] = ()
    experiences: tuple[dict[str, Any], ...] = ()
    kickoff: dict[str, Any] | None = None
    limitations: tuple[dict[str, Any], ...] = ()
    exceptions: tuple[dict[str, Any], ...] = ()
    checkpoints_text: str | None = None
    errors: tuple[str, ...] = ()


def _load_one(path: Path, errors: list[str]) -> dict[str, Any] | None:
    try:
        return load_yaml(path)
    except Exception as exc:  # noqa: BLE001 — a bad record is a finding, not a crash
        errors.append(f"{path.name}: {exc}")
        return None


def load_project_ledger(harness_dir: Path) -> LedgerData:
    """Load one project's ledger. Never raises."""
    errors: list[str] = []
    if not harness_dir.is_dir():
        return LedgerData(errors=(f"{harness_dir} does not exist",))

    tasks_dir = harness_dir / "tasks"
    tasks: list[dict[str, Any]] = []
    risks: dict[str, dict[str, Any]] = {}
    analyses: dict[str, dict[str, Any]] = {}

    if tasks_dir.is_dir():
        # The same 4-digit anchoring _store.load_tasks uses, applied per file so
        # one unparseable record does not abort the rest (load_tasks raises).
        for path in sorted(tasks_dir.glob("TASK-[0-9][0-9][0-9][0-9].yaml")):
            record = _load_one(path, errors)
            if record is not None:
                tasks.append(record)
        for path in sorted(tasks_dir.glob("TASK-[0-9][0-9][0-9][0-9].risk.yaml")):
            record = _load_one(path, errors)
            if record is not None:
                risks[path.name.split(".", 1)[0]] = record
        for path in sorted(tasks_dir.glob("TASK-[0-9][0-9][0-9][0-9].analysis.yaml")):
            record = _load_one(path, errors)
            if record is not None:
                analyses[path.name.split(".", 1)[0]] = record

    try:
        invariants = tuple(load_invariants(harness_dir))
    except Exception as exc:  # noqa: BLE001
        invariants = ()
        errors.append(f"invariants: {exc}")

    try:
        experiences = tuple(load_experiences(harness_dir))
    except Exception as exc:  # noqa: BLE001
        experiences = ()
        errors.append(f"experiences: {exc}")

    kickoff: dict[str, Any] | None = None
    kickoff_path = harness_dir / "kickoff.yaml"
    if kickoff_path.exists():
        kickoff = _load_one(kickoff_path, errors)

    limitations: tuple[dict[str, Any], ...] = ()
    exceptions: tuple[dict[str, Any], ...] = ()
    sanctioned_path = harness_dir / "sanctioned-exceptions.yaml"
    if sanctioned_path.exists():
        sanctioned = _load_one(sanctioned_path, errors)
        if sanctioned is not None:
            raw_lims = sanctioned.get("limitations")
            raw_exc = sanctioned.get("exceptions")
            limitations = tuple(x for x in raw_lims if isinstance(x, dict)) if isinstance(
                raw_lims, list
            ) else ()
            exceptions = tuple(x for x in raw_exc if isinstance(x, dict)) if isinstance(
                raw_exc, list
            ) else ()

    checkpoints_text: str | None = None
    checkpoints_path = harness_dir / "checkpoints.md"
    if checkpoints_path.exists():
        try:
            checkpoints_text = checkpoints_path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"checkpoints.md: {exc}")

    return LedgerData(
        tasks=tuple(tasks),
        risks=risks,
        analyses=analyses,
        invariants=invariants,
        experiences=experiences,
        kickoff=kickoff,
        limitations=limitations,
        exceptions=exceptions,
        checkpoints_text=checkpoints_text,
        errors=tuple(errors),
    )


def max_ledger_mtime(harness_dir: Path) -> float:
    """Newest mtime under `harness_dir`, or 0.0. Half of the snapshot cache key
    (the other half is HEAD): an uncommitted ledger edit changes this without
    changing HEAD, and must invalidate a memoized snapshot."""
    newest = 0.0
    if not harness_dir.is_dir():
        return newest
    for dirpath, _dirnames, filenames in os.walk(harness_dir):
        for name in filenames:
            try:
                newest = max(newest, os.stat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                continue
    return newest
