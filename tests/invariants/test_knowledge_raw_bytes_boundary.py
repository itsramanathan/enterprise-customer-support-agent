"""Static proof of the raw-bytes boundary contracts §12.1's "sanitize-
before-persist, restated" paragraph draws for TASK-0011's file storage
foundation: "No code path reads the raw object except the download stream
(12.5) and, from TASK-0012, the parse stage; a static invariant pins
that." Three structural properties, all AST/inspect-based, never a
runtime call — the LIVE half (an actual upload/download round-trips the
identical bytes, no Postgres row holds them) is `tests/api/
test_knowledge_blobs.py` and `tests/api/test_knowledge_pii_boundary.py`
under `@pytest.mark.infra`.

This file also carries the `BlobStore`-port-shape proof the launch
prompt named as a possible sibling file
(`test_blob_store_port_streams_only.py`) — folded in here rather than
split out: all three properties below are three views of the SAME
boundary ("raw bytes have exactly one legitimate reader, and it is never
a return value"), and the port-shape check (property 1) is the
structural anchor the other two build on. Reported as a deviation from
the launch prompt's suggested split.

1. **No `-> bytes` on the port.** `ports/blob_store.py`'s `BlobStore`
   Protocol has no method whose return annotation IS (or contains, for a
   `Coroutine`/`Awaitable` wrapper) `bytes` — and no class under
   `adapters/**` that structurally/explicitly conforms to `BlobStore`
   (the same duck-typed matching `_discovery.py::discover_provider_
   adapters` already uses) may add one either. `open_read` returns
   `AsyncIterator[bytes]` — a stream of chunks — which is deliberately
   NOT "returns `bytes`": the annotation's outermost type is
   `AsyncIterator`/`AsyncContextManager`, never `bytes` itself.

2. **`open_read(` has exactly one caller under `src/`.** The download
   route (`api/routes/knowledge.py`) is pinned as the current allowlist,
   enumerated from the AST, not hand-maintained prose — a second call
   site anywhere else under `src/` fails this test until the allowlist is
   deliberately widened. The reconciler (`adapters/knowledge/
   blob_reconciler.py`) only calls `stat`/`delete` (contracts §12.4) —
   confirmed here as a negative-shape assertion, not merely stated.

3. **No raw-bytes-derived value reaches a persisted row.** Every function
   or method under `src/` whose body contains a string literal `INSERT
   INTO {knowledge_source_versions,knowledge_chunks,audit_events}` takes
   no parameter (besides `self`) annotated `bytes` — the shape a raw
   object's bytes would have to travel through to reach one of these
   INSERTs. `finalize_file_source`/`finalize_file_version` (TASK-0011
   group (b)) persist `blob_sha256`/`byte_size`/`file_name` — all
   provenance/metadata computed BEFORE this method is entered (the
   stream-and-hash loop in `routes/knowledge.py::_stream_upload`), never
   the object itself.
"""
from __future__ import annotations

import ast
from pathlib import Path

from ._discovery import _iter_source_files, discover_provider_adapters

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"
PORTS_DIR = SRC_ROOT / "ports"
BLOB_STORE_PATH = PORTS_DIR / "blob_store.py"

# Property 2's pinned allowlist: the only modules under src/ permitted to
# call `open_read(` at HEAD. A second call site anywhere else must widen
# this deliberately, not silently pass. TASK-0012 group (c) adds
# `adapters/knowledge/file_processing.py` as the second and last reader
# (contracts §13.4 step 2, ADR 0041 decision 6, INV-KNOW-0005's own
# `expires_when`) -- widened in the SAME group that lands the new call
# site, per that invariant's own instruction.
_OPEN_READ_ALLOWLIST = frozenset({"api/routes/knowledge.py", "adapters/knowledge/file_processing.py"})

_INSERT_TABLES = ("knowledge_source_versions", "knowledge_chunks", "audit_events")


# --- (1) no `-> bytes` on the BlobStore port or any conforming adapter ------


def _annotation_is_or_wraps_bytes(annotation: ast.expr | None) -> bool:
    """True if `annotation` IS `bytes`, or is a `Coroutine`/`Awaitable`-
    style generic whose LAST type argument is `bytes` (the shape an
    `async def foo(...) -> bytes` or a `Coroutine[Any, Any, bytes]` alias
    would carry). Deliberately does NOT match `AsyncIterator[bytes]` or
    `AsyncContextManager[BlobWriter]` — those wrap a STREAM, not a
    return-the-whole-object shape; `bytes` as a generic's type argument
    for those two containers is exactly `open_read`'s legitimate shape
    and must not be flagged."""
    if annotation is None:
        return False
    if isinstance(annotation, ast.Constant) and annotation.value is None:
        return False
    if isinstance(annotation, ast.Name) and annotation.id == "bytes":
        return True
    if isinstance(annotation, ast.Attribute) and annotation.attr == "bytes":
        return True
    if isinstance(annotation, ast.Subscript):
        base = annotation.value
        base_name = base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else None)
        if base_name in ("Coroutine", "Awaitable"):
            sl = annotation.slice
            args = sl.elts if isinstance(sl, ast.Tuple) else [sl]
            if args and _annotation_is_or_wraps_bytes(args[-1]):
                return True
    return False


def _blob_store_protocol() -> ast.ClassDef:
    tree = ast.parse(BLOB_STORE_PATH.read_text(encoding="utf-8"), filename=str(BLOB_STORE_PATH))
    return next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BlobStore")


def _method_defs(cls: ast.ClassDef) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def test_blob_store_protocol_is_discovered_and_non_empty() -> None:
    """structural-only, non-vacuity guard."""
    methods = _method_defs(_blob_store_protocol())
    assert methods, "BlobStore Protocol has no methods at HEAD — discovery would be vacuous"


def test_blob_store_port_has_no_bytes_returning_method() -> None:
    """structural-only: AST over ports/blob_store.py, same class as every
    other static invariant here. `open_write`/`open_read` return
    `AsyncContextManager[BlobWriter]`/`AsyncIterator[bytes]` — neither
    annotation's outermost type is `bytes`."""
    violations = [m.name for m in _method_defs(_blob_store_protocol()) if _annotation_is_or_wraps_bytes(m.returns)]
    assert not violations, (
        f"BlobStore.{violations}: no method on this port may return -> bytes (contracts §12.2/§12.9: "
        f"\"no `-> bytes` on the port\") — bytes must always be streamed, never returned whole"
    )


def test_no_adapter_conforming_to_blobstore_adds_a_bytes_returning_method() -> None:
    """structural-only: reuses `_discovery.discover_provider_adapters`'s
    own duck-typed (explicit-inheritance OR structural-superset) matching
    to find every class under adapters/** that conforms to `BlobStore`,
    then re-parses each such class's own method defs (not inherited) for
    a `-> bytes` annotation. A conforming adapter is free to ADD extra
    methods beyond the Protocol's surface — this only forbids one of
    THOSE extra methods (or an override of a Protocol method) from
    returning bytes whole."""
    conforming = {d.identifier.split(" -> ")[0] for d in discover_provider_adapters(REPO_ROOT) if d.identifier.endswith("-> BlobStore")}
    assert conforming, "expected at least one adapter class to conform to BlobStore at HEAD (LocalBlobStore)"

    adapters_root = SRC_ROOT / "adapters"
    violations: list[str] = []
    for path in _iter_source_files(adapters_root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in conforming:
                for method in _method_defs(node):
                    if _annotation_is_or_wraps_bytes(method.returns):
                        violations.append(f"{node.name}.{method.name} ({path.relative_to(REPO_ROOT)})")
    assert not violations, f"adapter method(s) returning -> bytes on a BlobStore-conforming class: {violations}"


def test_a_bytes_returning_method_on_the_protocol_is_detected_red() -> None:
    """RED-case fixture — a synthetic Protocol, never the real port."""
    source = (
        "class _Fixture(Protocol):\n"
        "    def open_write(self, key: str) -> AsyncContextManager[BlobWriter]: ...\n"
        "    def open_read(self, key: str) -> AsyncIterator[bytes]: ...\n"
        "    async def read_all(self, key: str) -> bytes: ...\n"
    )
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    methods = _method_defs(cls)
    assert {m.name for m in methods} == {"open_write", "open_read", "read_all"}
    violations = [m.name for m in methods if _annotation_is_or_wraps_bytes(m.returns)]
    assert violations == ["read_all"], (
        "fixture must flag ONLY the whole-object read_all -> bytes method, never open_read's "
        "AsyncIterator[bytes] stream shape"
    )


# --- (2) open_read( has exactly the pinned allowlist of callers ------------


def _open_read_call_sites() -> dict[str, list[int]]:
    sites: dict[str, list[int]] = {}
    for path in _iter_source_files(SRC_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        lines = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open_read"
        ]
        if lines:
            sites[str(path.relative_to(SRC_ROOT))] = lines
    return sites


def test_open_read_call_sites_are_discovered_and_non_empty() -> None:
    """structural-only: non-vacuity guard, reads source files under src/
    and calls no runtime behaviour."""
    assert _open_read_call_sites(), "no open_read( call site found under src/ — discovery would be vacuous"


def test_open_read_is_called_only_from_the_pinned_allowlist() -> None:
    """structural-only: AST call-site scan over src/, same class as every
    other static invariant here. Contracts §12.1: "No code path reads the
    raw object except the download stream (12.5) and, from TASK-0012, the
    parse stage" — TASK-0012 group (c) has now landed
    `adapters/knowledge/file_processing.py` as the second and last
    reader, so today's allowlist is exactly those two modules."""
    sites = _open_read_call_sites()
    violations = {path: lines for path, lines in sites.items() if path not in _OPEN_READ_ALLOWLIST}
    assert not violations, (
        f"open_read( called from outside the pinned allowlist {sorted(_OPEN_READ_ALLOWLIST)}: "
        f"{violations} — widen the allowlist deliberately (e.g. TASK-0012's parse stage) or remove "
        f"the call site"
    )


def test_the_reconciler_never_calls_open_read() -> None:
    """structural-only: AST call-site scan over one source file, calls
    no runtime behaviour — same class as every other static invariant
    here. Contracts §12.4: the reconciler only `stat`s and `delete`s
    objects — it never reads their bytes. Negative-shape assertion: this
    specific module has zero open_read( call sites (already implied by
    it not appearing in `_open_read_call_sites()`'s keys, restated here
    by name for the exact claim §12.9 makes)."""
    reconciler_path = SRC_ROOT / "adapters" / "knowledge" / "blob_reconciler.py"
    assert str(reconciler_path.relative_to(SRC_ROOT)) not in _open_read_call_sites()


def test_a_second_open_read_call_site_is_detected_red(tmp_path: Path) -> None:
    """RED-case fixture — a synthetic module, never the real source tree."""
    fixture_root = tmp_path / "src"
    fixture_root.mkdir()
    fixture_module = fixture_root / "rogue.py"
    fixture_module.write_text("async def leak(store, key):\n    async for chunk in store.open_read(key):\n        pass\n")
    tree = ast.parse(fixture_module.read_text(), filename=str(fixture_module))
    lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open_read"
    ]
    assert lines, "fixture must actually call open_read( for this test to mean anything"
    assert str(fixture_module.relative_to(fixture_root)) not in _OPEN_READ_ALLOWLIST


# --- (3) no INSERT-site parameter is typed bytes ----------------------------


def _insert_functions() -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, Path]]:
    found: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, Path]] = []
    for path in _iter_source_files(SRC_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            literals = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            if any(f"INSERT INTO {table}" in lit for lit in literals for table in _INSERT_TABLES):
                found.append((node, path))
    return found


def _bytes_typed_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    args = list(func.args.args) + list(func.args.kwonlyargs) + list(func.args.posonlyargs)
    return [a.arg for a in args if a.arg != "self" and _annotation_is_or_wraps_bytes(a.annotation) or (a.arg != "self" and isinstance(a.annotation, ast.Name) and a.annotation.id == "bytes")]


def test_insert_functions_are_discovered_and_non_empty() -> None:
    """structural-only, non-vacuity guard."""
    found = _insert_functions()
    assert found, (
        f"no function under src/ found with an INSERT INTO {_INSERT_TABLES} string literal — "
        "discovery would be vacuous"
    )


def test_no_insert_function_takes_a_bytes_typed_parameter() -> None:
    """structural-only: AST scan over every function/method under src/
    whose body contains one of the three pinned INSERT literals, same
    class as every other static invariant here. A `bytes`-typed
    parameter on one of these is exactly the shape a raw object's bytes
    would need to travel through to reach a persisted row — content,
    file_name, blob_sha256 and the audit before/after are all computed
    as str/dict BEFORE any of these functions is entered."""
    violations = []
    for func, path in _insert_functions():
        bad = _bytes_typed_params(func)
        if bad:
            violations.append(f"{path.relative_to(REPO_ROOT)}::{func.name}({bad})")
    assert not violations, f"INSERT-site function(s) with a bytes-typed parameter: {violations}"


def test_a_bytes_typed_insert_parameter_is_detected_red() -> None:
    """RED-case fixture — a synthetic method, never the real repository."""
    source = (
        "class _Fixture:\n"
        "    async def unsafe_finalize(self, connection, raw: bytes):\n"
        "        await connection.execute(\n"
        "            'INSERT INTO knowledge_source_versions (content) VALUES ($1)', raw\n"
        "        )\n"
    )
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
    func = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef))
    literals = [n.value for n in ast.walk(func) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert any(f"INSERT INTO {table}" in lit for lit in literals for table in _INSERT_TABLES)
    assert _bytes_typed_params(func) == ["raw"]
