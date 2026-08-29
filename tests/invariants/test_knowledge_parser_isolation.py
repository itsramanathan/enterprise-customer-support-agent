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

# Review fix (2026-08-29): the five parser libraries themselves must
# appear in NO module's imports except the child entry point's
# (`parser_sandbox.py`) — an encrypted-PDF/page-count check that opens
# `pypdf` in the PARENT is exactly the "full structural parse of hostile
# bytes outside the isolated child" the isolation boundary exists to
# prevent (ADR 0041 §2.2/§2.3). Import names, not distribution names:
# `python-docx` imports as `docx`, `beautifulsoup4` imports as `bs4`.
_PARSER_LIBRARIES = frozenset({"pypdf", "docx", "openpyxl", "bs4", "defusedxml"})

# Per-library allow-list for the check below: which modules may import
# each of `_PARSER_LIBRARIES`' five names. All five default to
# `parser_sandbox.py` only. `defusedxml` ALSO has a second, narrowly-
# scoped exemption (TASK-0014.5, owner decision 2026-08-29): sitemap XML
# is small structural remote content parsed in the worker; defusedxml is
# the hardening layer there, not a document parser -- it is not the
# "full structural parse of hostile bytes outside the isolated child"
# this invariant exists to catch, which is why the exemption is scoped
# to `defusedxml` alone and does not extend to `pypdf`/`docx`/
# `openpyxl`/`bs4`.
_PARSER_LIBRARY_ALLOWED_MODULES: dict[str, frozenset[str]] = {
    lib: frozenset({"adapters/knowledge/parser_sandbox.py"}) for lib in _PARSER_LIBRARIES
} | {
    "defusedxml": frozenset(
        {
            "adapters/knowledge/parser_sandbox.py",
            "adapters/knowledge/sitemap.py",
        }
    )
}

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


def _parser_library_hits() -> dict[str, set[str]]:
    """path (relative to SRC_ROOT) -> set of parser-library names it
    imports, for EVERY file under `src/` (not scope-limited to
    `adapters/knowledge`/`api` like `_isolation_lib_hits` — a parser
    library leaking into, say, a route module would be just as much a
    defect as one leaking into `parser_policy.py`)."""
    hits: dict[str, set[str]] = {}
    for path in _iter_source_files(SRC_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found = _imported_top_level_names(tree) & _PARSER_LIBRARIES
        if found:
            hits[str(path.relative_to(SRC_ROOT))] = found
    return hits


def test_the_five_parser_libraries_are_discovered_and_non_empty() -> None:
    """structural-only: non-vacuity guard (EXP-0006) — if this ever finds
    NOTHING, the proof below would vacuously pass on a codebase that
    deleted `parser_sandbox.py`'s extraction dispatch entirely."""
    hits = _parser_library_hits()
    assert hits, "no pypdf/docx/openpyxl/bs4/defusedxml import found anywhere under src/"


def test_parser_libraries_are_imported_only_in_the_child_entry_point() -> None:
    """structural-only: AST import scan over ALL of `src/`, same class as
    every other static invariant here. Review fix (2026-08-29): a
    parent-side `pypdf.PdfReader(...)` call to answer "is this PDF
    encrypted?"/"how many pages?" is a full structural parse of hostile
    bytes OUTSIDE the isolated child — exactly the surface ADR 0041
    §2.2/§2.3 puts the child there to contain. `parser_policy.py` now
    answers both questions (and the DOCX/XLSX equivalent) by magic bytes
    only for PDF's own magic prefix, deferring encryption/page-count to
    the child; this pins that none of the five libraries reappear in the
    parent, or anywhere else, ever -- except `defusedxml`'s second,
    narrowly-scoped exemption for `sitemap.py`
    (`_PARSER_LIBRARY_ALLOWED_MODULES`, TASK-0014.5)."""
    hits = _parser_library_hits()
    violations: dict[str, set[str]] = {}
    for path, libs in hits.items():
        disallowed = {lib for lib in libs if path not in _PARSER_LIBRARY_ALLOWED_MODULES.get(lib, frozenset())}
        if disallowed:
            violations[path] = disallowed
    assert not violations, f"parser library imported outside its allowed module(s): {violations}"
    # And parser_sandbox.py itself DOES import at least one -- otherwise
    # the allowlist would be proving nothing either.
    assert any(lib in hits.get("adapters/knowledge/parser_sandbox.py", set()) for lib in _PARSER_LIBRARIES)


def test_a_parser_library_import_outside_the_child_is_detected_red(tmp_path: Path) -> None:
    """structural-only: RED-case fixture (EXP-0006) — a synthetic module
    under `tmp_path`, never the real source tree, proving the scan
    actually flags a violation rather than passing on any input."""
    fixture_root = tmp_path / "src"
    scoped_dir = fixture_root / "adapters" / "knowledge"
    scoped_dir.mkdir(parents=True)
    rogue = scoped_dir / "rogue_policy.py"
    rogue.write_text("from pypdf import PdfReader\n\ndef is_encrypted(data):\n    return PdfReader(data).is_encrypted\n")

    tree = ast.parse(rogue.read_text(encoding="utf-8"), filename=str(rogue))
    found = _imported_top_level_names(tree) & _PARSER_LIBRARIES
    assert found == {"pypdf"}, "fixture must actually import a parser library for this test to mean anything"
    assert "adapters/knowledge/rogue_policy.py" not in _PARSER_LIBRARY_ALLOWED_MODULES["pypdf"]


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
