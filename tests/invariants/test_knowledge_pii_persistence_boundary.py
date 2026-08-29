"""Static proof of the PII-persistence seam (TASK-0004 c1-6,
`docs/specs/phase2-contracts.md` §1 "Sanitize before persist").

Formulation (stated, not left implicit): every method of
`AsyncpgWorkspaceAgentRepository` whose SQL literal contains `INSERT INTO
knowledge_source_versions` also contains a DIRECT call to
`sanitize(` somewhere in its own AST body (not through a helper one hop
away — `create_source`/`append_source_version` both call
`adapters.knowledge.sanitizer.sanitize` inline, precisely so this
one-hop-free check can certify them without call-graph resolution, the
same E1 limitation `test_read_then_write_atomicity.py`'s own docstring
names for this codebase's discovery tooling).

This is the STATIC half of the proof; `tests/api/test_knowledge_pii_
boundary.py` (`@pytest.mark.infra`) is the live half — reading back the
actual bytes Postgres holds for seeded PII. Neither replaces the other:
this file can prove the SEAM exists at every version-row INSERT site
without a database; only the live test can prove the seam actually
scrubs a wire value that reaches disk.

`stage_chunks` (writes `knowledge_chunks`, not `knowledge_source_versions`)
is deliberately OUT of this formulation's scope: chunk text is derived
from a version's already-sanitized `content` column
(`InlineIngestionRunner` loads it via `get_source_version` and chunks
that, never raw request input), so there is no second sanitize-call site
to require there — see `tests/api/test_knowledge_pii_boundary.py`'s
`chunk_rows` assertions for the live proof that this derivation actually
holds.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_PATH = REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "repository.py"


def _repository_class() -> ast.ClassDef:
    tree = ast.parse(REPOSITORY_PATH.read_text(encoding="utf-8"))
    return next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository"
    )


def _method_source_contains_sql_insert_into(method: ast.AsyncFunctionDef, table: str) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if f"INSERT INTO {table}" in node.value:
                return True
    return False


def _method_calls_sanitize_directly(method: ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(method):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "sanitize":
                return True
            if isinstance(func, ast.Attribute) and func.attr == "sanitize":
                return True
    return False


def _methods_inserting_into_knowledge_source_versions() -> list[ast.AsyncFunctionDef]:
    cls = _repository_class()
    return [
        n
        for n in cls.body
        if isinstance(n, ast.AsyncFunctionDef)
        and _method_source_contains_sql_insert_into(n, "knowledge_source_versions")
    ]


def test_discovery_of_version_inserting_methods_is_non_vacuous() -> None:
    """structural-only: a non-vacuity guard for
    `test_every_version_inserting_method_calls_sanitize_directly` below —
    it and that test share the same AST-walking discovery helper
    (`_methods_inserting_into_knowledge_source_versions`), and its only
    job is making sure that helper can't silently find nothing and pass
    the real check by vacuous truth. No product-code behaviour to pair
    with, same shape as `test_provider_adapters_category_is_non_vacuous`
    elsewhere in this directory."""
    methods = _methods_inserting_into_knowledge_source_versions()
    assert methods, (
        "expected at least one AsyncpgWorkspaceAgentRepository method to INSERT INTO "
        "knowledge_source_versions at HEAD (create_source, append_source_version) — a change "
        "that moved these writes elsewhere would silently defeat this invariant if it found nothing"
    )


def test_every_version_inserting_method_calls_sanitize_directly() -> None:
    violations = [
        m.name for m in _methods_inserting_into_knowledge_source_versions() if not _method_calls_sanitize_directly(m)
    ]
    assert not violations, (
        f"repository method(s) INSERT INTO knowledge_source_versions without a direct "
        f"sanitize(...) call in their own body — a new/edited persistence path bypassing "
        f"the PII seam (phase2-contracts.md §1): {violations}"
    )



# ---------------------------------------------------------------------------
# TASK-0011 (d): every persisted `file_name` value flows through
# `normalise_filename` before reaching a `finalize_file_source`/
# `finalize_file_version` call — contracts §12.6: "A filename is never
# part of a storage key" / §1's PII seam extended to filenames ("PII in a
# filename is PII"). `routes/knowledge.py::_stream_upload` is the ONE
# place `normalise_filename` is called (`file_name = normalise_filename(
# ...)`) and it RETURNS that value as the third element of its tuple;
# both call sites (`upload_source`, `upload_source_version`) unpack
# `_stream_upload`'s return into a local also named `file_name` and pass
# it straight through as the `file_name=` keyword to `repository.
# finalize_file_*`. This is a ONE-HOP check by identifier consistency
# (the same "identifier is the seam" discipline `idempotency_boundaries`/
# `provenance_flows` already use in `_discovery.py`), not full call-graph
# resolution — sufficient because the real code binds `file_name` by that
# exact name at every hop (`_stream_upload`'s own local, its return
# position, the call sites' unpack target, and the keyword argument
# name); an edit that broke the naming convention would be caught by the
# discovery non-vacuity guard failing to find the pattern at all, not by
# a false green.
# ---------------------------------------------------------------------------

ROUTES_PATH = REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "routes" / "knowledge.py"
_FINALIZE_METHODS = ("finalize_file_source", "finalize_file_version")


def _routes_tree() -> ast.Module:
    return ast.parse(ROUTES_PATH.read_text(encoding="utf-8"), filename=str(ROUTES_PATH))


def _stream_upload_binds_file_name_from_normalise_filename(tree: ast.Module) -> bool:
    """True iff a function named `_stream_upload` assigns a local
    literally named `file_name` from a call whose func resolves to
    `normalise_filename` (`ast.Name` or `ast.Attribute` either shape),
    anywhere in its own body."""
    for func in ast.walk(tree):
        if not (isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name == "_stream_upload"):
            continue
        for node in ast.walk(func):
            if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
                continue
            target = node.targets[0]
            if not (isinstance(target, ast.Name) and target.id == "file_name"):
                continue
            value = node.value
            if isinstance(value, ast.Call):
                fn = value.func
                if (isinstance(fn, ast.Name) and fn.id == "normalise_filename") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "normalise_filename"
                ):
                    return True
    return False


def _finalize_calls_with_file_name_kwarg(tree: ast.Module) -> list[ast.Call]:
    """Every call anywhere in the module to a method named
    `finalize_file_source`/`finalize_file_version` that supplies a
    `file_name=` keyword argument."""
    calls = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _FINALIZE_METHODS:
            continue
        for kw in node.keywords:
            if kw.arg == "file_name":
                calls.append(node)
    return calls


def _enclosing_function(tree: ast.Module, target: ast.Call) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            node is target for node in ast.walk(func)
        ):
            return func
    return None


def _file_name_kwarg_is_bound_via_stream_upload(tree: ast.Module, call: ast.Call) -> bool:
    """For `call`'s `file_name=` keyword: the value must be a plain
    `ast.Name` (never a fresh expression at the call site), AND that name
    must be bound, earlier in the enclosing function, by an assignment
    (a plain `Assign` or a tuple-unpacking `Assign`) whose right-hand
    side is an `await _stream_upload(...)` call — the one function proven
    (by `_stream_upload_binds_file_name_from_normalise_filename` above)
    to source its own `file_name` local from `normalise_filename`."""
    kwarg_value = next(kw.value for kw in call.keywords if kw.arg == "file_name")
    if not isinstance(kwarg_value, ast.Name):
        return False
    name = kwarg_value.id

    func = _enclosing_function(tree, call)
    if func is None:
        return False

    for node in ast.walk(func):
        if not isinstance(node, ast.Assign):
            continue
        target = node.targets[0] if len(node.targets) == 1 else None
        bound_here = (isinstance(target, ast.Name) and target.id == name) or (
            isinstance(target, ast.Tuple) and any(isinstance(elt, ast.Name) and elt.id == name for elt in target.elts)
        )
        if not bound_here:
            continue
        value = node.value
        awaited = value.value if isinstance(value, ast.Await) else value
        if isinstance(awaited, ast.Call):
            fn = awaited.func
            if (isinstance(fn, ast.Name) and fn.id == "_stream_upload") or (
                isinstance(fn, ast.Attribute) and fn.attr == "_stream_upload"
            ):
                return True
    return False


def test_stream_upload_sources_file_name_from_normalise_filename() -> None:
    """structural-only, non-vacuity + property guard in one: proves the
    ONE seam (`_stream_upload`) every finalize call site is trusted to
    have gone through actually calls `normalise_filename`, so the
    one-hop check below isn't trusting an unproven intermediate."""
    assert _stream_upload_binds_file_name_from_normalise_filename(_routes_tree()), (
        "_stream_upload no longer binds a local named file_name from normalise_filename(...) — "
        "the one-hop finalize-call check below would be trusting an unproven intermediate"
    )


def test_finalize_file_name_calls_are_discovered_and_non_empty() -> None:
    """structural-only, non-vacuity guard for the property test below."""
    calls = _finalize_calls_with_file_name_kwarg(_routes_tree())
    assert calls, (
        "no finalize_file_source/finalize_file_version call with a file_name= keyword found in "
        "routes/knowledge.py — discovery would be vacuous"
    )


def test_every_finalize_call_sources_file_name_via_stream_upload() -> None:
    """structural-only: AST scan over routes/knowledge.py, same class as
    every other static invariant here. Every `file_name=` argument at a
    `finalize_file_*` call site must be a Name bound (in the same
    function) from `await _stream_upload(...)` — the function proven
    above to source it from `normalise_filename`."""
    tree = _routes_tree()
    violations = [
        call.lineno for call in _finalize_calls_with_file_name_kwarg(tree) if not _file_name_kwarg_is_bound_via_stream_upload(tree, call)
    ]
    assert not violations, (
        f"finalize_file_source/finalize_file_version call(s) at line(s) {violations} pass a "
        "file_name= argument not traceably bound from _stream_upload's normalise_filename(...) "
        "result — an unsanitized/unnormalised filename could reach a persisted row (contracts §12.6)"
    )


def test_an_unbound_file_name_argument_is_detected_red() -> None:
    """RED-case fixture — a synthetic route module, never the real one."""
    source = (
        "async def _stream_upload(request):\n"
        "    file_name = normalise_filename(raw)\n"
        "    return fields, blob, file_name, mime_type\n"
        "\n"
        "async def upload_source(request):\n"
        "    raw_name = request.headers.get('X-Filename')  # bypasses normalise_filename entirely\n"
        "    source = await repository.finalize_file_source(file_name=raw_name)\n"
    )
    tree = ast.parse(source)
    assert _stream_upload_binds_file_name_from_normalise_filename(tree)
    calls = _finalize_calls_with_file_name_kwarg(tree)
    assert calls, "fixture must actually call finalize_file_source with file_name= for this test to mean anything"
    assert not _file_name_kwarg_is_bound_via_stream_upload(tree, calls[0])


def test_a_method_that_inserts_without_sanitizing_is_detected_red() -> None:
    """RED-case fixture — a synthetic method, never the real class."""
    source = '''
class _Fixture:
    async def unsafe_write(self, connection):
        await connection.execute("INSERT INTO knowledge_source_versions (content) VALUES ($1)", raw_text)

    async def safe_write(self, connection):
        cleaned = sanitize(raw_text)
        await connection.execute("INSERT INTO knowledge_source_versions (content) VALUES ($1)", cleaned)
'''
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    methods = [
        n
        for n in cls.body
        if isinstance(n, ast.AsyncFunctionDef)
        and _method_source_contains_sql_insert_into(n, "knowledge_source_versions")
    ]
    assert {m.name for m in methods} == {"unsafe_write", "safe_write"}
    violations = [m.name for m in methods if not _method_calls_sanitize_directly(m)]
    assert violations == ["unsafe_write"]
