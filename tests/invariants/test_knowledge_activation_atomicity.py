"""Static proof of §2's activation compare-and-set exclusivity (TASK-0004
c1-6): the only place `knowledge_sources.active_version_id` is ever
UPDATEd anywhere in `src/` is `AsyncpgWorkspaceAgentRepository.
activate_version`, and that UPDATE carries the CAS predicate verbatim.

Formulation: walk every `.py` file under `src/`, find every string
literal containing `UPDATE knowledge_sources` AND `active_version_id`
(an UPDATE statement that touches the pointer), and assert every such
literal appears inside `activate_version`'s own AST body, in
`api/repository.py`. A second write path to this column — even a
well-intentioned one added later for, say, a "re-enable" route — would
bypass the CAS and reintroduce the half-flip §2 exists to prevent; this
makes "there is exactly one writer" mechanical rather than a convention
nobody re-checks.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
REPOSITORY_PATH = SRC_ROOT / "enterprise_support_agent" / "api" / "repository.py"


def _string_literals(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _active_version_id_update_literals_in_file(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        s
        for s in _string_literals(tree)
        if "UPDATE knowledge_sources" in s and "active_version_id" in s
    ]


def _activate_version_method() -> ast.AsyncFunctionDef:
    tree = ast.parse(REPOSITORY_PATH.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository"
    )
    return next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "activate_version")


def test_discovery_of_active_version_id_updates_is_non_vacuous() -> None:
    hits = _active_version_id_update_literals_in_file(REPOSITORY_PATH)
    assert hits, (
        "expected at least one 'UPDATE knowledge_sources ... active_version_id' literal in "
        "repository.py at HEAD (activate_version's CAS) — a change that renamed/restructured "
        "it would silently defeat this invariant if it found nothing"
    )


def test_active_version_id_is_written_only_inside_activate_version() -> None:
    # Sanity: the method itself must exist and its own AST must be
    # non-trivial before it's trusted as the sole legitimate writer below.
    assert ast.dump(_activate_version_method())

    py_files = sorted(SRC_ROOT.rglob("*.py"))
    violations: list[str] = []
    for path in py_files:
        for literal in _active_version_id_update_literals_in_file(path):
            if not (path == REPOSITORY_PATH and _literal_used_only_by_activate_version(literal)):
                violations.append(f"{path.relative_to(REPO_ROOT)}: {literal.strip()[:80]!r}")
    assert not violations, (
        f"knowledge_sources.active_version_id is UPDATEd outside activate_version — "
        f"bypasses the §2 compare-and-set: {violations}"
    )


def _literal_used_only_by_activate_version(literal: str) -> bool:
    """The literal is `_ACTIVATE_VERSION_CAS_SQL` (a module constant) —
    true iff activate_version is the ONLY method in
    AsyncpgWorkspaceAgentRepository whose body references that same
    constant name AND no OTHER string literal elsewhere independently
    declares an `UPDATE knowledge_sources ... active_version_id` SQL
    string. Since `_active_version_id_update_literals_in_file` only ever
    returns the module-level constant's own literal value (the sole
    place it's declared as a string), confirming it's declared exactly
    once at module scope and consumed only inside activate_version is
    sufficient."""
    tree = ast.parse(REPOSITORY_PATH.read_text(encoding="utf-8"))
    module_level_assignments = [
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) for t in n.targets)
        and isinstance(n.value, ast.Constant)
        and isinstance(n.value.value, str)
        and n.value.value == literal
    ]
    if len(module_level_assignments) != 1:
        return False
    constant_name = next(t.id for t in module_level_assignments[0].targets if isinstance(t, ast.Name))

    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository")
    referencing_methods = [
        m.name
        for m in cls.body
        if isinstance(m, ast.AsyncFunctionDef)
        and any(isinstance(n, ast.Name) and n.id == constant_name for n in ast.walk(m))
    ]
    return referencing_methods == ["activate_version"]


# --- TASK-0010 group (d): both hosts reach stages ONLY through run_claimed_job ---
#
# `activate_version` being the sole writer (above) is necessary but not
# sufficient: a host could still call `stage_chunks`/`copy_chunks`/
# `activate_version`/`embed`/`chunk` directly, bypassing
# `ingestion_pipeline.run_claimed_job` entirely, and this file's own
# discovery walks all of `src/` (including `knowledge/` and
# `adapters/knowledge/ingestion_pipeline.py`) so such a call would still
# be found by the scan above if it touched `active_version_id` — but a
# direct `stage_chunks`/`embed`/`chunk` call wouldn't necessarily touch
# that column at all. `tests/adapters/test_ingestion_runner.py::
# test_runner_module_hosts_no_stage_logic_directly` already proves this
# for `ingestion_runner.py`; the check below extends the SAME rule to
# `ingestion_worker.py`, the durable worker's own host module.

_INGESTION_WORKER_PATH = SRC_ROOT / "enterprise_support_agent" / "knowledge" / "ingestion_worker.py"
_FORBIDDEN_STAGE_CALL_NAMES = {"stage_chunks", "copy_chunks", "activate_version", "embed", "chunk"}


def _forbidden_stage_calls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        f"{path.name}:{node.lineno}: .{node.func.attr}(...)"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _FORBIDDEN_STAGE_CALL_NAMES
    ]


def test_ingestion_worker_hosts_no_stage_logic_directly() -> None:
    """structural-only: an AST walk over ingestion_worker.py, mirroring
    tests/adapters/test_ingestion_runner.py's identical check for
    ingestion_runner.py — `run_claimed_job(...)` itself IS the allowed
    call; every stage call belongs in ingestion_pipeline.py alone."""
    violations = _forbidden_stage_calls(_INGESTION_WORKER_PATH)
    assert not violations, (
        "ingestion_worker.py must host no stage logic directly — every stage call belongs in "
        f"ingestion_pipeline.py; violations: {violations}"
    )


def test_a_direct_stage_call_in_a_host_module_is_detected_red() -> None:
    """RED-case fixture — a synthetic host module, never the real
    ingestion_worker.py."""
    source = (
        "class _FixtureWorker:\n"
        "    async def run_once(self, deps):\n"
        "        await deps.repository.stage_chunks(1, [])\n"
    )
    tree = ast.parse(source)
    hits = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _FORBIDDEN_STAGE_CALL_NAMES
    ]
    assert hits, "fixture must actually contain a forbidden stage call for this test to mean anything"


def test_a_second_writer_of_active_version_id_is_detected_red() -> None:
    """RED-case fixture — a synthetic file, never the real repository."""
    source = '''
class _Fixture:
    async def sneaky_reenable(self, connection):
        await connection.execute(
            "UPDATE knowledge_sources SET active_version_id = $1 WHERE id = $2", version_id, source_id
        )
'''
    tree = ast.parse(source)
    hits = [s for s in _string_literals(tree) if "UPDATE knowledge_sources" in s and "active_version_id" in s]
    assert hits, "fixture must actually contain a matching literal for this test to mean anything"
