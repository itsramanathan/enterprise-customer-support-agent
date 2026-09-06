"""Static proof that every write to `knowledge_sources.active_version_id`
anywhere in `src/` is GUARDED (§2's activation compare-and-set,
TASK-0004 c1-6; extended by §16.4's re-enable, TASK-0016).

Formulation: walk every `.py` file under `src/`, find every string
literal containing `UPDATE knowledge_sources` AND `active_version_id`
(an UPDATE statement that touches the pointer), and assert each one
belongs to a permitted writer AND carries that writer's guard predicate
**verbatim in its own SQL**.

AMENDED 2026-08-30 (TASK-0016, orchestrator ruling, advisor-reviewed).
This file previously required exactly ONE writer, `activate_version`, and
its docstring named the anticipated violation: *"A second write path to
this column — even a well-intentioned one added later for, say, a
're-enable' route — would bypass the CAS and reintroduce the half-flip §2
exists to prevent."* That prediction was exactly right about the shape
and wrong about this case, and the reason is worth keeping:

**§16.4's re-enable must clear the pointer.** `disable_source` leaves
`active_version_id` in place, `_SOURCE_SELECT_SQL` joins the active
version with no `disabled_at` predicate, and `derive_source_status`
returns `"active"` as soon as `disabled_at` clears. So an enable that did
NOT clear the pointer would hand back a source that is `"active"` and
answering from a snapshot nobody re-approved — EXP-0010's class and
EXP-0002's shipped instance. §16.4's own wire comment
(`# active_version_id is null`), its "must be trained again" prose, and
the frozen proof id
`test_enable_clears_disabled_at_and_leaves_active_version_null` all
require the null. "Leaves alone" there forbids RESTORING a pointer.

**Why the second writer cannot half-flip.** A disabled source's pointer
is QUIESCENT: `_ACTIVATE_VERSION_CAS_SQL` itself requires
`disabled_at IS NULL`, so `activate_version` can never race
`enable_source`'s clear. A job in flight before the disable that survives
the window fails its own CAS and reports "activation lost" — fail-safe,
and exactly what §2 already does. The two writers are therefore disjoint
by predicate, not merely by convention.

**Why guards are asserted as strings.** The real property was never "one
writer"; it was "no UNGUARDED writer". A bare method-name allowlist would
let a future unguarded `UPDATE ... SET active_version_id = ...` inside a
permitted method straight through — the original hole, reopened. So each
permitted writer's guard predicate must appear verbatim in the same
literal, and `test_every_permitted_pointer_writer_is_present_and_guarded`
checks the other direction so the rule cannot shrink to whatever happens
to still match.

No ADR: this docstring and TASK-0016's §16.4 contract line carry the
decision record and cross-reference each other.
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


# TASK-0016 (§16.4): the TWO permitted writers of this column, and the
# guard predicate each one must carry VERBATIM in its own SQL.
#
# This is deliberately not a method-name allowlist. Naming `enable_source`
# as permitted and stopping there would let a future UNGUARDED
# `UPDATE knowledge_sources SET active_version_id = ...` inside that same
# method through — precisely the hole the original single-writer rule
# existed to close. Requiring the guard as a string keeps the real
# property mechanical: **no unguarded writer**, rather than "one writer".
_PERMITTED_POINTER_WRITERS: dict[str, tuple[str, ...]] = {
    # §2's compare-and-set. `disabled_at IS NULL` is also what makes the
    # second writer safe — see this module's docstring.
    "activate_version": (
        "disabled_at IS NULL",
        "active_version_id IS NOT DISTINCT FROM",
    ),
    # §16.4's re-enable. Only ever fires on the disabled -> enabled
    # transition, which is what stops it clearing a serving source.
    "enable_source": ("disabled_at IS NOT NULL",),
}


def _repository_methods_containing(literal: str) -> list[str]:
    """Methods of `AsyncpgWorkspaceAgentRepository` whose own body
    contains `literal` as a string constant. Adjacent string literals are
    concatenated by the compiler, so a multi-line SQL string written as
    several quoted fragments is ONE constant here — which is what lets a
    guard clause on its own line still be found."""
    tree = ast.parse(REPOSITORY_PATH.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository"
    )
    return [
        m.name
        for m in cls.body
        if isinstance(m, ast.AsyncFunctionDef) and literal in _string_literals(m)
    ]


def _owning_writer(literal: str) -> str | None:
    """The single permitted writer this literal belongs to, or `None`.

    Two shapes are recognised, because the two writers are written
    differently and neither should be forced to imitate the other:
    a module-level constant consumed by exactly one method
    (`_ACTIVATE_VERSION_CAS_SQL`), and a literal inline in one method's
    own body (`enable_source`'s UPDATE)."""
    inline = _repository_methods_containing(literal)
    if len(inline) == 1:
        return inline[0]
    if inline:
        # The same SQL inline in two methods is two writers, however it is
        # spelled.
        return None
    return _module_constant_consumer(literal)


def test_active_version_id_is_written_only_by_a_guarded_permitted_writer() -> None:
    """Amended 2026-08-30 (TASK-0016, orchestrator ruling) from
    single-writer to TWO GUARDED writers. See this module's docstring for
    why the second writer is safe; the §16.4 pre-gate contract line
    cross-references this test."""
    # Sanity: the method itself must exist and its own AST must be
    # non-trivial before it's trusted as a legitimate writer below.
    assert ast.dump(_activate_version_method())

    py_files = sorted(SRC_ROOT.rglob("*.py"))
    violations: list[str] = []
    for path in py_files:
        for literal in _active_version_id_update_literals_in_file(path):
            if path != REPOSITORY_PATH:
                violations.append(
                    f"{path.relative_to(REPO_ROOT)}: pointer write outside repository.py: "
                    f"{literal.strip()[:80]!r}"
                )
                continue
            writer = _owning_writer(literal)
            if writer not in _PERMITTED_POINTER_WRITERS:
                violations.append(
                    f"{path.relative_to(REPO_ROOT)}: writer {writer!r} is not permitted: "
                    f"{literal.strip()[:80]!r}"
                )
                continue
            # THE GUARD, asserted as a string. A permitted method name is
            # not enough — the predicate has to be there.
            missing = [g for g in _PERMITTED_POINTER_WRITERS[writer] if g not in literal]
            if missing:
                violations.append(
                    f"{path.relative_to(REPO_ROOT)}: {writer} writes active_version_id without "
                    f"its guard {missing!r}: {literal.strip()[:80]!r}"
                )
    assert not violations, (
        f"knowledge_sources.active_version_id is UPDATEd by an unpermitted or UNGUARDED writer — "
        f"bypasses the §2 compare-and-set: {violations}"
    )


def test_every_permitted_pointer_writer_is_present_and_guarded() -> None:
    """The other direction, so the check above cannot pass by finding
    nothing. Each permitted writer must actually exist and must actually
    carry its guard — a rename, or a guard quietly dropped, fails here
    rather than silently shrinking the rule to whatever still matches."""
    found: dict[str, list[str]] = {name: [] for name in _PERMITTED_POINTER_WRITERS}
    for literal in _active_version_id_update_literals_in_file(REPOSITORY_PATH):
        writer = _owning_writer(literal)
        if writer in found:
            found[writer].append(literal)

    for name, guards in _PERMITTED_POINTER_WRITERS.items():
        assert found[name], (
            f"{name} no longer contains an 'UPDATE knowledge_sources ... active_version_id' "
            f"literal — either it was renamed/restructured (update _PERMITTED_POINTER_WRITERS) "
            f"or this invariant has silently stopped covering it"
        )
        for literal in found[name]:
            for guard in guards:
                assert guard in literal, f"{name} lost its guard {guard!r}: {literal.strip()[:80]!r}"


def _module_constant_consumer(literal: str) -> str | None:
    """For a literal declared as a module-level constant (that is
    `_ACTIVATE_VERSION_CAS_SQL`): the name of the ONE method that
    consumes it, or `None` if it is declared more than once at module
    scope or consumed by anything other than exactly one method.

    Returning the consumer's NAME rather than a bool is what lets the
    caller then demand that consumer's guard predicate — the amendment's
    whole point. Two consumers is `None`, i.e. a violation: a shared CAS
    constant would make "which method may flip the pointer" unanswerable
    from the constant alone."""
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
        return None
    constant_name = next(t.id for t in module_level_assignments[0].targets if isinstance(t, ast.Name))

    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository")
    referencing_methods = [
        m.name
        for m in cls.body
        if isinstance(m, ast.AsyncFunctionDef)
        and any(isinstance(n, ast.Name) and n.id == constant_name for n in ast.walk(m))
    ]
    return referencing_methods[0] if len(referencing_methods) == 1 else None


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
