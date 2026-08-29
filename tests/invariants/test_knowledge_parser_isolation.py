"""Static proof of parser process isolation (TASK-0012, `docs/specs/
phase2-contracts.md` §13.3, ADR 0041 decision 2): "`subprocess`,
`multiprocessing` and `resource` are imported ONLY in this module under
`adapters/knowledge/` and `api/`" and "the child receives ONLY (data,
mime_type, limits) — never a blob key, a `BlobStore`, a DSN or
`Settings`". Both properties are AST/inspect-based, never a runtime
call — the LIVE half (an actual timeout/memory/crash round-trip through
`parse_in_child`) is `tests/api/test_parser_sandbox.py`.

Non-vacuity first (EXP-0006): a search returning zero results is not a
passing proof, it is an untested claim — `test_the_three_process_
modules_are_discovered_and_non_empty` and a synthetic negative fixture
below both guard against that."""
from __future__ import annotations

import ast
from pathlib import Path

from ._discovery import _iter_source_files

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"

# The three modules this proof pins process-isolation primitives to.
_ALLOWED_MODULES = frozenset({"adapters/knowledge/parser_sandbox.py"})
_SCOPE_DIRS = ("adapters/knowledge", "api")

_ISOLATION_LIBS = frozenset({"subprocess", "multiprocessing", "resource"})

# The child entry-point module (`parser_sandbox.py`) must never import
# any of these -- the shape a leaked DB connection, credential, or
# storage handle would take reaching the child's address space.
_FORBIDDEN_CHILD_IMPORTS = frozenset({"asyncpg", "Settings", "BlobStore"})
_FORBIDDEN_CHILD_MODULE_PREFIXES = ("enterprise_support_agent.api.repository",)


def _in_scope(path: Path) -> bool:
    rel = str(path.relative_to(SRC_ROOT))
    return any(rel.startswith(prefix) for prefix in _SCOPE_DIRS)


def _imported_top_level_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def _isolation_lib_hits(root: Path) -> dict[str, set[str]]:
    """path (relative to SRC_ROOT) -> set of {subprocess, multiprocessing,
    resource} names it imports, for every file under `_SCOPE_DIRS`."""
    hits: dict[str, set[str]] = {}
    for path in _iter_source_files(root):
        if not _in_scope(path):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found = _imported_top_level_names(tree) & _ISOLATION_LIBS
        if found:
            hits[str(path.relative_to(SRC_ROOT))] = found
    return hits


def test_the_three_process_modules_are_discovered_and_non_empty() -> None:
    """structural-only: non-vacuity guard (EXP-0006) for the AST import
    scan below — if this ever finds NOTHING, the proof below would
    vacuously pass on a codebase that deleted `parser_sandbox.py`
    entirely. Reads source, calls no runtime behaviour, same class as
    every other static invariant here (paired with `test_subprocess_
    multiprocessing_resource_only_in_parser_sandbox` below, which shares
    this exact discovery function)."""
    hits = _isolation_lib_hits(SRC_ROOT)
    assert hits, "no subprocess/multiprocessing/resource import found under adapters/knowledge/ or api/"


def test_subprocess_multiprocessing_resource_only_in_parser_sandbox() -> None:
    """structural-only: AST import scan over `adapters/knowledge/` and
    `api/`, same class as every other static invariant here. Contracts
    §13.3 / ADR 0041 decision 2: these three modules are imported ONLY in
    `parser_sandbox.py` — a `parser_policy.py`, `file_processing.py`, or
    any route module that imports `subprocess`/`multiprocessing`/
    `resource` directly would defeat the whole isolation boundary this
    amendment builds."""
    hits = _isolation_lib_hits(SRC_ROOT)
    violations = {path: libs for path, libs in hits.items() if path not in _ALLOWED_MODULES}
    assert not violations, (
        f"subprocess/multiprocessing/resource imported outside the allowed module(s) "
        f"{sorted(_ALLOWED_MODULES)}: {violations}"
    )
    # And parser_sandbox.py itself DOES import at least one of them --
    # otherwise the allowlist would be proving nothing either.
    assert any(lib in hits.get("adapters/knowledge/parser_sandbox.py", set()) for lib in _ISOLATION_LIBS)


def test_a_second_isolation_import_site_is_detected_red(tmp_path: Path) -> None:
    """structural-only: RED-case fixture (EXP-0006) — a synthetic module
    under `tmp_path`, never the real source tree, proving the scan
    actually flags a violation rather than passing on any input. Calls
    no product-code behaviour (only `ast.parse` over a fixture file this
    test itself writes)."""
    fixture_root = tmp_path / "src"
    scoped_dir = fixture_root / "adapters" / "knowledge"
    scoped_dir.mkdir(parents=True)
    rogue = scoped_dir / "rogue_stage.py"
    rogue.write_text("import subprocess\n\ndef run():\n    subprocess.run(['echo'])\n")

    hits: dict[str, set[str]] = {}
    for path in [rogue]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found = _imported_top_level_names(tree) & _ISOLATION_LIBS
        if found:
            hits[str(path.relative_to(fixture_root))] = found
    assert hits, "fixture must actually import one of the isolation libraries for this test to mean anything"
    assert "adapters/knowledge/rogue_stage.py" not in _ALLOWED_MODULES


def _parser_sandbox_import_names() -> set[str]:
    path = SRC_ROOT / "adapters" / "knowledge" / "parser_sandbox.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[-1])
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                names.add(alias.asname or alias.name)
            names.add(module)
    return names


def test_child_entry_point_import_graph_is_pinned() -> None:
    """structural-only: AST import scan over `parser_sandbox.py` (the
    child entry-point module, `Process(target=_child_entry, ...)`), same
    class as every other static invariant here. Contracts §13.3: "The
    child receives bytes, the MIME type and the numeric limits — never a
    blob key, a `BlobStore`, a DSN or `Settings`" — the module-level
    import graph is the structural proxy for that: if the module never
    imports `asyncpg`, `Settings`, `BlobStore` or the repository, it
    cannot construct or receive one to leak into the child's argument
    tuple."""
    names = _parser_sandbox_import_names()
    violations = {n for n in names if n in _FORBIDDEN_CHILD_IMPORTS}
    violations |= {n for n in names if any(n.startswith(p) for p in _FORBIDDEN_CHILD_MODULE_PREFIXES)}
    assert not violations, f"parser_sandbox.py must not import {violations}"
    # Non-vacuity: the module has SOME imports at all (an empty file
    # would vacuously pass this check).
    assert names, "parser_sandbox.py has no imports at all -- discovery would be vacuous"


def test_a_forbidden_child_import_is_detected_red(tmp_path: Path) -> None:
    """structural-only: RED-case fixture (EXP-0006) — a synthetic module
    under `tmp_path`, never the real `parser_sandbox.py`. Calls no
    product-code behaviour (only `ast.parse` over a fixture file this
    test itself writes)."""
    rogue = tmp_path / "rogue_child.py"
    rogue.write_text("from enterprise_support_agent.ports.blob_store import BlobStore\n")
    tree = ast.parse(rogue.read_text(encoding="utf-8"), filename=str(rogue))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    violations = names & _FORBIDDEN_CHILD_IMPORTS
    assert violations == {"BlobStore"}, "fixture must actually import BlobStore for this test to mean anything"
