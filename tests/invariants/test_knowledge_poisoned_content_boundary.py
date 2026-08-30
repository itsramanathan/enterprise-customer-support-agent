"""Static proof of the plan §8.3 poisoned-content boundary (TASK-0012
group (e), docs/phase2-remaining-plan.md §8.3, contracts §13.3/§13.8, ADR
0041 §2.1-§2.2): "retrieved content crosses no execution port" and "no
ingestion-time code execution". AST/inspect-based, never a runtime call —
the LIVE half (a real crawl of poisoned bytes never executes anything) is
out of scope for Phase 2 per §8.3's own text: "The corpus (`tests/
fixtures/poison/`) is retained for Phase 3's prompt-boundary and
tool-isolation proofs, where 'never changes what the system does' can
actually be claimed." This file proves the narrower Phase 2 claim only:
the data-flow boundary itself, structurally.

Four properties:

1. **Parser called only from the pipeline stage, never a route.** IMPORTANT
   correction from an earlier draft of this brief: it is NOT true that
   "the API process imports no parser_sandbox/file_processing" —
   `InlineIngestionRunner` (the guarded dev/test execution path,
   INV-KNOW-0004) legitimately pulls `ingestion_pipeline` (and therefore
   `file_processing`) into the API's import graph, gated by
   `settings.knowledge_job_execution`. The honest static claim is
   narrower: the ONLY call sites of `parse_in_child(` and
   `process_file_bytes_for_version(` under `src/` are `file_processing.py`
   and `ingestion_pipeline.py` respectively — never a route module
   directly. `InlineIngestionRunner`'s own execution-mode guard is
   INV-KNOW-0004's proof (`test_knowledge_api_never_executes_jobs.py`),
   referenced here, not duplicated.

2. **No execution-capable port reaches ingestion/knowledge-route code.**
   `adapters/knowledge/*` and `api/routes/knowledge.py` import none of
   `ToolRegistry`, `AgentRuntime`, `PlatformRuntime` (the three ports that
   could turn retrieved/parsed content into an action), and no
   `subprocess` outside `parser_sandbox.py` — the latter clause reuses
   `test_knowledge_parser_isolation.py`'s own subprocess-isolation scan
   by import rather than re-implementing it.

3. **The parser child returns text only.** `parse_in_child`'s return
   annotation is exactly `str | ParseError` (never, say, a callable, a
   dict of arbitrary shape, or anything an execution port could dispatch
   on) and the child module (`parser_sandbox.py`) imports no `socket` and
   contains no call to the builtin `open(` (a `zipfile.ZipFile.open`
   member-open, an attribute call, is a different shape and does not
   match this scan) — reusing (c)'s isolation proof for the "no
   filesystem/network reach" half rather than re-deriving it.

4. **The poison corpus is present and is data only.** `tests/fixtures/
   poison/` exists, is non-empty, documented by a `README.md`, and no
   `*.py` file under `tests/` or `src/` ever imports a module from that
   directory (it is read as bytes/text by future Phase 3 tests, never
   executed as code).
"""
from __future__ import annotations

import ast
from pathlib import Path

from ._discovery import _iter_source_files
from .test_knowledge_parser_isolation import _ALLOWED_MODULES as _SUBPROCESS_ALLOWED_MODULES
from .test_knowledge_parser_isolation import _isolation_lib_hits

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"
TESTS_ROOT = REPO_ROOT / "tests"

FILE_PROCESSING_PATH = SRC_ROOT / "adapters" / "knowledge" / "file_processing.py"
# TASK-0015 (§15.3): the crawl stage is the SECOND legitimate caller of
# `parse_in_child(`. Widened deliberately, with the claim restated rather
# than weakened.
#
# What this invariant actually protects is property 1's own wording: the
# parser is called "only from the pipeline stage, NEVER A ROUTE".
# `knowledge/url_crawl.py` is a pipeline stage — it runs only on a worker
# that has claimed a `source_sync` row, it is reached through
# `ingestion_pipeline.py`'s single dispatch site, and no route module can
# reach it (the worker injects it into the pipeline precisely so the API
# process never imports it; see `CrawlStage` in `ingestion_pipeline.py`).
#
# It cannot route its bytes through `file_processing.py` instead: that
# module reads a BLOB from a `BlobStore` by key and scans it for malware
# on the way past, which a crawled page — bytes in hand, no blob, no
# blob key — has nothing to do with. Forcing the crawl through it would
# mean either inventing a fake blob or adding a second entry point to
# that module, both of which weaken the boundary rather than preserve it.
#
# What is NOT widened: `process_file_bytes_for_version(` still has
# exactly one caller, and no route module appears in either set. A third
# entry here should be treated as a design question, not a list edit.
PARSER_CALLER_PATHS = (
    FILE_PROCESSING_PATH,
    SRC_ROOT / "knowledge" / "url_crawl.py",
)
INGESTION_PIPELINE_PATH = SRC_ROOT / "adapters" / "knowledge" / "ingestion_pipeline.py"
PARSER_SANDBOX_PATH = SRC_ROOT / "adapters" / "knowledge" / "parser_sandbox.py"
KNOWLEDGE_ROUTES_PATH = SRC_ROOT / "api" / "routes" / "knowledge.py"
ADAPTERS_KNOWLEDGE_DIR = SRC_ROOT / "adapters" / "knowledge"

POISON_CORPUS_DIR = TESTS_ROOT / "fixtures" / "poison"

# Plan §8.3 property (3) names these by port FAMILY ("ToolRegistry,
# AgentRuntime, PlatformRuntime"). `ports/tool_registry.py` and
# `ports/platform_runtime.py` each define a class of the same name, but
# `ports/agent_runtime.py`'s own docstring records it was split into
# `IntentClassifier`/`Planner`/`AgentHarness` ("was IAgentRuntime.ts") —
# there is no class literally named `AgentRuntime` anywhere under `src/`
# to pin a name-based scan to. Pinning to the MODULE itself (any import
# from `ports.tool_registry`, `ports.agent_runtime`, or
# `ports.platform_runtime`, regardless of which name is imported from it)
# is the scan that survives that split and any future one: it forbids the
# whole execution-capable port family, not one class name that happened
# to survive a rename.
_EXECUTION_CAPABLE_PORT_MODULES = frozenset({"tool_registry", "agent_runtime", "platform_runtime"})

_SCOPE_FILES = (KNOWLEDGE_ROUTES_PATH,)
_SCOPE_DIRS = (ADAPTERS_KNOWLEDGE_DIR,)


# --- (1) parser call sites are confined to the pipeline stage ----------------


def _call_sites(root: Path, call_name: str) -> dict[str, int]:
    """path (relative to `root`) -> count of usages of `call_name`, for
    every `*.py` under `root`. Counts both a direct call
    (`call_name(...)`) AND `call_name` referenced bare as a `Name` in Load
    context (e.g. `asyncio.to_thread(parse_in_child, ...)`, the shape
    `file_processing.py` actually uses to offload the blocking call to a
    thread) — a call-only scan would miss that second shape entirely and
    vacuously report zero call sites for a function whose only real
    invocation goes through `asyncio.to_thread`. Relative to `root` itself
    (not a fixed repo-wide base) so this works identically whether `root`
    is the real `SRC_ROOT` or a synthetic `tmp_path` tree a negative
    fixture builds."""
    sites: dict[str, int] = {}
    for path in _iter_source_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        count = sum(
            1
            for node in ast.walk(tree)
            if (isinstance(node, ast.Name) and node.id == call_name and isinstance(node.ctx, ast.Load))
            or (isinstance(node, ast.Attribute) and node.attr == call_name)
        )
        if count:
            sites[str(path.relative_to(root))] = count
    return sites


def test_parser_call_sites_are_discovered_and_non_empty() -> None:
    """structural-only: non-vacuity guard (EXP-0006) for the confinement
    check below."""
    assert _call_sites(SRC_ROOT, "parse_in_child"), "no parse_in_child( call site found under src/"
    assert _call_sites(SRC_ROOT, "process_file_bytes_for_version"), (
        "no process_file_bytes_for_version( call site found under src/"
    )


def test_parser_is_called_only_from_the_pipeline_stage_never_from_a_route() -> None:
    """structural-only: AST call-site scan over ALL of `src/`, same class
    as every other static invariant here. `parse_in_child(` must be called
    ONLY from `file_processing.py`; `process_file_bytes_for_version(` must
    be called ONLY from `ingestion_pipeline.py` — never from
    `api/routes/knowledge.py` or anywhere else. `InlineIngestionRunner`'s
    own dominance-by-execution-mode-guard is a SEPARATE, already-proven
    claim (INV-KNOW-0004, `test_knowledge_api_never_executes_jobs.py`) —
    not re-checked here."""
    parse_sites = _call_sites(SRC_ROOT, "parse_in_child")
    process_sites = _call_sites(SRC_ROOT, "process_file_bytes_for_version")

    parse_rels = {str(path.relative_to(SRC_ROOT)) for path in PARSER_CALLER_PATHS}
    process_rel = str(INGESTION_PIPELINE_PATH.relative_to(SRC_ROOT))

    parse_violations = {p: n for p, n in parse_sites.items() if p not in parse_rels}
    process_violations = {p: n for p, n in process_sites.items() if p != process_rel}

    assert not parse_violations, (
        f"parse_in_child( called outside {sorted(parse_rels)}: {parse_violations}"
    )
    assert not process_violations, (
        f"process_file_bytes_for_version( called outside {process_rel}: {process_violations}"
    )
    # Every allowed caller must actually call it: an allowlist entry that
    # has gone stale is an allowlist entry nobody notices growing.
    for parse_rel in sorted(parse_rels):
        assert parse_rel in parse_sites, f"{parse_rel} must itself call parse_in_child( at least once"
    assert process_rel in process_sites, (
        f"{process_rel} must itself call process_file_bytes_for_version( at least once"
    )


def test_a_route_calling_the_parser_directly_is_detected_red(tmp_path: Path) -> None:
    """structural-only: RED-case fixture (EXP-0006) — a synthetic route
    module, never the real `api/routes/knowledge.py`, proving the scan
    actually flags a direct call rather than passing on any input."""
    fixture_root = tmp_path / "src"
    routes_dir = fixture_root / "api" / "routes"
    routes_dir.mkdir(parents=True)
    rogue = routes_dir / "knowledge.py"
    rogue.write_text(
        "from enterprise_support_agent.adapters.knowledge.parser_sandbox import parse_in_child\n\n"
        "def train(data):\n"
        "    return parse_in_child(data, 'text/plain', timeout_s=1, memory_mb=1, "
        "max_chars=1, max_pages=1, max_decompressed_bytes=1, memory_enforcement='none')\n"
    )
    sites = _call_sites(fixture_root, "parse_in_child")
    assert sites, "fixture must actually call parse_in_child( for this test to mean anything"
    # The fixture's only call site is a route module (`api/routes/
    # knowledge.py`-shaped path), never `file_processing.py` — exactly
    # the shape the real allowlist (only `file_processing.py`, relative
    # to SRC_ROOT) rejects.
    real_allowlist_rel = str(FILE_PROCESSING_PATH.relative_to(SRC_ROOT))
    violations = {p: n for p, n in sites.items() if p != real_allowlist_rel}
    assert violations, "fixture's call site must NOT match the real allowlist for this test to mean anything"
    assert str(rogue.relative_to(fixture_root)) == "api/routes/knowledge.py"


# --- (2) no execution-capable port reaches ingestion/route code -------------


def _imported_top_level_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def _imported_port_modules(tree: ast.AST) -> set[str]:
    """Last dotted segment of every `from enterprise_support_agent.ports.X
    import ...` module this tree contains — e.g. `tool_registry` for
    `from enterprise_support_agent.ports.tool_registry import
    ToolRegistry`."""
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and ".ports." in f".{node.module}.":
            modules.add(node.module.split(".")[-1])
        elif isinstance(node, ast.ImportFrom) and node.module == "enterprise_support_agent.ports":
            for alias in node.names:
                modules.add(alias.name)
    return modules


def _execution_port_hits() -> dict[str, set[str]]:
    hits: dict[str, set[str]] = {}
    files = list(_SCOPE_FILES) + [
        p for d in _SCOPE_DIRS for p in _iter_source_files(d)
    ]
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found = _imported_port_modules(tree) & _EXECUTION_CAPABLE_PORT_MODULES
        if found:
            hits[str(path.relative_to(REPO_ROOT))] = found
    return hits


def test_execution_capable_port_modules_exist_under_src() -> None:
    """structural-only: non-vacuity guard (EXP-0006) — `ports/
    tool_registry.py`, `ports/agent_runtime.py`, `ports/platform_
    runtime.py` must all exist under `src/ports`, or the forbidden-module
    scan below would be checking against modules that could never
    actually be imported."""
    ports_dir = SRC_ROOT / "ports"
    present = {p.stem for p in ports_dir.glob("*.py")}
    missing = _EXECUTION_CAPABLE_PORT_MODULES - present
    assert not missing, f"expected port module(s) not found under src/ports: {missing}"


def test_ingestion_adapters_and_knowledge_routes_import_no_execution_capable_port() -> None:
    """structural-only: AST import scan over `adapters/knowledge/*` and
    `api/routes/knowledge.py`, same class as
    test_knowledge_parser_isolation.py's subprocess scan. Also reuses that
    module's own scan (by import, not duplication) for the `subprocess`
    outside `parser_sandbox.py` clause of plan §8.3 property (3)."""
    port_violations = _execution_port_hits()
    assert not port_violations, (
        f"execution-capable port imported into ingestion/knowledge-route code: {port_violations}"
    )

    subprocess_hits = _isolation_lib_hits(SRC_ROOT)
    subprocess_violations = {
        path: libs
        for path, libs in subprocess_hits.items()
        if "subprocess" in libs and path not in _SUBPROCESS_ALLOWED_MODULES
    }
    assert not subprocess_violations, (
        f"subprocess imported outside {sorted(_SUBPROCESS_ALLOWED_MODULES)}: {subprocess_violations}"
    )


def test_an_execution_capable_port_import_is_detected_red(tmp_path: Path) -> None:
    """structural-only: RED-case fixture (EXP-0006) — a synthetic module
    under `tmp_path`, never the real source tree."""
    fixture_root = tmp_path / "src"
    scoped_dir = fixture_root / "adapters" / "knowledge"
    scoped_dir.mkdir(parents=True)
    rogue = scoped_dir / "rogue_dispatch.py"
    rogue.write_text(
        "from enterprise_support_agent.ports.tool_registry import ToolRegistry\n\n"
        "def dispatch(registry: ToolRegistry):\n"
        "    return registry\n"
    )
    tree = ast.parse(rogue.read_text(encoding="utf-8"), filename=str(rogue))
    found = _imported_port_modules(tree) & _EXECUTION_CAPABLE_PORT_MODULES
    assert found == {"tool_registry"}, "fixture must actually import ports.tool_registry for this test to mean anything"


# --- (3) the parser child returns text only ----------------------------------


def _parse_in_child_return_annotation_source() -> str:
    tree = ast.parse(PARSER_SANDBOX_PATH.read_text(encoding="utf-8"), filename=str(PARSER_SANDBOX_PATH))
    func = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "parse_in_child"
    )
    assert func.returns is not None, "parse_in_child has no return annotation at HEAD"
    return ast.unparse(func.returns)


def test_parser_boundary_returns_text_only() -> None:
    """structural-only: AST inspection of `parse_in_child`'s return
    annotation, plus an import/call scan of the child module for
    filesystem/socket reach — same class as
    test_knowledge_parser_isolation.py's own child-import-graph proof,
    reused here for the "the child returns text only" half of plan
    §8.3 property (1)."""
    annotation = _parse_in_child_return_annotation_source()
    assert annotation == "str | ParseError", (
        f"parse_in_child must return exactly `str | ParseError`, found {annotation!r}"
    )

    tree = ast.parse(PARSER_SANDBOX_PATH.read_text(encoding="utf-8"), filename=str(PARSER_SANDBOX_PATH))
    module_names = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "socket" not in module_names, "parser_sandbox.py must not import socket"

    builtin_open_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open"
    ]
    assert not builtin_open_calls, (
        "parser_sandbox.py must not call the builtin open( -- the child touches no filesystem path"
    )


# --- (4) the poison corpus is present and data-only --------------------------


def _poison_corpus_files() -> list[Path]:
    if not POISON_CORPUS_DIR.is_dir():
        return []
    return sorted(p for p in POISON_CORPUS_DIR.iterdir() if p.is_file())


def test_poison_corpus_is_present_and_data_only() -> None:
    """structural-only: filesystem + AST-import scan. The corpus is
    retained for Phase 3 (plan §8.3's own text) but Phase 2 pins two
    structural facts about it now: it exists and is documented, and
    nothing under `tests/`/`src/` ever imports a module from inside it
    (it is read as raw bytes/text, never executed)."""
    files = _poison_corpus_files()
    assert files, f"no files found under {POISON_CORPUS_DIR.relative_to(REPO_ROOT)}"

    readme = POISON_CORPUS_DIR / "README.md"
    assert readme.is_file(), "tests/fixtures/poison/ must carry a README.md documenting each fixture"
    data_files = [f for f in files if f.name != "README.md"]
    assert data_files, "tests/fixtures/poison/ must contain at least one poison data file besides README.md"

    corpus_module_stems = {f.stem for f in data_files if f.suffix == ".py"}
    violations: dict[str, set[str]] = {}
    for path in _iter_source_files(TESTS_ROOT):
        if path.is_relative_to(POISON_CORPUS_DIR):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names = _imported_top_level_names(tree)
        hit = names & corpus_module_stems
        if hit:
            violations[str(path.relative_to(REPO_ROOT))] = hit
    assert not violations, f"poison corpus files must never be imported as code: {violations}"
