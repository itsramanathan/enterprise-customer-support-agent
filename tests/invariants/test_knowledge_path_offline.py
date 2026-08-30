"""TASK-0004 group (f), F4: the knowledge slice must be provably offline —
no module under `adapters/knowledge/` or `routes/knowledge.py` imports a
network client, and the deterministic embedding provider actually wired by
default (`Settings.knowledge_embedding_provider = "deterministic"`,
api/config.py) performs no I/O of its own.

Static-only, same discipline as `tests/invariants/test_e2e_fixture_disposal.py`'s
"structural-only" tests: this is a source-shape guarantee (does the module
import one of a known set of network-client packages), not something a
runtime call can prove more strongly — the real behavioural offline
guarantee (no test in this suite ever touches the network) is the whole
`tests/` and `tests/invariants/` directories being safe to run with no
network available at all, which every other test file already exercises.
`embedding_managed_platform.py` (ADR 0004's non-default managed-platform
strategy) is included in the scan even though it is not the wired default —
it is a STUB (returns a canned vector, no HTTP), and the point of scanning
every module in the package rather than just the wired one is that the
next adapter added to this directory is covered the day it lands, without
anyone remembering to add it to a hand-kept list.
"""
from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ADAPTERS_KNOWLEDGE_DIR = _REPO_ROOT / "src" / "enterprise_support_agent" / "adapters" / "knowledge"
_ROUTES_KNOWLEDGE_FILE = _REPO_ROOT / "src" / "enterprise_support_agent" / "api" / "routes" / "knowledge.py"

# Known network-client package roots. Matched against the top-level module
# name of every import (`import httpx` -> "httpx"; `from openai import X` ->
# "openai"), never a substring search, so a local module that merely
# CONTAINS one of these words as a substring (there is none today, but the
# point is not to rely on that) can't produce a false positive.
_NETWORK_CLIENT_MODULES = frozenset(
    {
        "httpx",
        "requests",
        "aiohttp",
        "urllib3",
        "http",  # stdlib http.client — a raw socket-level HTTP client
        "boto3",
        "botocore",
        "openai",
        "anthropic",
        "grpc",
        "websockets",
    }
)



# §14.12 (TASK-0015, DEC-04). The offline-first guarantee this file proves
# is about the DEFAULT path: KNOWLEDGE_EMBEDDING_PROVIDER defaults to
# "deterministic", so no test and no development run ever reaches the
# openai_compatible adapter — reaching it requires an operator to set a
# base URL, a model id and a key that have no defaults and no literals
# anywhere under src/. An adapter whose whole purpose is to call a
# configured HTTP endpoint cannot also satisfy "imports no network
# client", so it is excluded by name rather than by weakening the scan.
#
# What keeps the exclusion honest: the module still cannot be reached by
# accident (test_the_default_deterministic_embedding_provider_performs_no_io
# below proves the default-wired provider does no I/O at runtime), and
# the exclusion is asserted non-vacuous in
# test_the_contract_exempt_module_still_exists.
_CONTRACT_EXEMPT_MODULES = frozenset({"embedding_openai_compatible.py"})


def _knowledge_module_files() -> list[Path]:
    files = [
        path
        for path in sorted(_ADAPTERS_KNOWLEDGE_DIR.glob("*.py"))
        if path.name not in _CONTRACT_EXEMPT_MODULES
    ]
    assert files, f"no modules found under {_ADAPTERS_KNOWLEDGE_DIR} — discovery is broken."
    return [*files, _ROUTES_KNOWLEDGE_FILE]


def test_the_contract_exempt_module_still_exists() -> None:
    """EXP-0006, for the exclusion rather than the scan: a §14.12
    exemption naming a module that has been renamed or deleted quietly
    covers nothing, and the next module to take that filename inherits
    the silence. Fail on the absence, not only on a violation."""
    for name in _CONTRACT_EXEMPT_MODULES:
        assert (_ADAPTERS_KNOWLEDGE_DIR / name).is_file(), (
            f"{name} is exempted from the offline-first scan but does not exist — "
            "remove the exemption rather than leaving it to cover a future module silently"
        )


def _top_level_imports(source: str, path: Path) -> set[str]:
    tree = ast.parse(source, filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module is not None and node.level == 0:  # level > 0 is a relative import
                modules.add(node.module.split(".")[0])
    return modules


def test_discovery_finds_knowledge_modules() -> None:
    """Non-vacuity floor (EXP-0006 pattern) — an empty enumeration would
    make every check below pass vacuously.

    structural-only: enumerates files on disk and calls no behaviour; its
    behavioural sibling in this module is
    test_no_knowledge_module_imports_a_network_client, which relies on this
    same discovery, but that test is ALSO structural (a source-shape scan),
    so this floor has no non-structural sibling of its own — same posture
    as test_e2e_fixture_disposal.py's test_discovery_finds_browser_specs.
    """
    files = _knowledge_module_files()
    assert len(files) >= 5, f"expected at least 5 knowledge modules (adapters + routes), found {len(files)}: {files}"


def test_no_knowledge_module_imports_a_network_client() -> None:
    """structural-only: a source-shape scan (does a module's import list
    intersect a known set of network-client package names) — its
    behavioural sibling is test_the_default_deterministic_embedding_provider_performs_no_io
    below, which actually calls the default-wired provider and proves NO
    I/O at runtime rather than merely absence of an import statement; that
    test is the real behavioural proof this static scan can't itself be."""
    offenders: list[str] = []
    for path in _knowledge_module_files():
        source = path.read_text(encoding="utf-8")
        imported = _top_level_imports(source, path)
        hit = imported & _NETWORK_CLIENT_MODULES
        if hit:
            offenders.append(f"{path.relative_to(_REPO_ROOT)}: imports {sorted(hit)}")

    assert not offenders, (
        "knowledge module(s) import a network client, breaking the offline-first guarantee "
        f"(docs/harness-fix-plan.md M8; CLAUDE.md 'offline-first tests'):\n  " + "\n  ".join(offenders)
    )


def test_the_default_deterministic_embedding_provider_performs_no_io() -> None:
    """The default-wired provider (`Settings.knowledge_embedding_provider =
    "deterministic"`) must be more than "imports no network client" —
    proves it actually returns without touching the network by
    monkeypatching socket creation to raise, then calling it for real."""
    import asyncio
    import socket

    from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
        DeterministicEmbeddingProvider,
    )

    def _refuse_socket(*args: object, **kwargs: object) -> None:
        raise AssertionError("DeterministicEmbeddingProvider must never open a socket")

    # The event loop itself opens a socketpair for its self-pipe on
    # creation — build it BEFORE patching socket.socket, so only the
    # provider's own embed() call (awaited on this already-running loop)
    # is under the refusal, not asyncio's own plumbing.
    loop = asyncio.new_event_loop()
    original_socket = socket.socket
    socket.socket = _refuse_socket  # type: ignore[assignment,misc]
    try:
        provider = DeterministicEmbeddingProvider(dimensions=64)
        result = loop.run_until_complete(provider.embed(["hello world", "second chunk"]))
        assert len(result) == 2 and all(len(vec) == 64 for vec in result), (
            "the deterministic provider must return one real embedding vector per input text"
        )
    finally:
        socket.socket = original_socket  # type: ignore[assignment,misc]
        loop.close()


def test_a_module_that_imports_a_network_client_is_detected_red(tmp_path: Path) -> None:
    """RED fixture, proved on a throwaway file — never on the real
    package — so the detection mechanism itself is shown to actually
    trigger, not merely to have never found anything.

    structural-only: exercises the same pure source-parsing helper
    (_top_level_imports) that test_no_knowledge_module_imports_a_network_client
    calls on real files above; this is the RED-fixture proof that the
    detection logic itself fires, not an additional behavioural claim
    about running code."""
    offender = tmp_path / "fake_adapter.py"
    offender.write_text("import httpx\n\ndef f() -> None:\n    httpx.get('https://example.com')\n")

    source = offender.read_text(encoding="utf-8")
    imported = _top_level_imports(source, offender)
    assert imported & _NETWORK_CLIENT_MODULES == {"httpx"}


def test_a_relative_import_is_not_mistaken_for_a_network_client(tmp_path: Path) -> None:
    """A local relative import (`from . import something`) must not be
    flagged — `ast.ImportFrom.level > 0` marks it relative, and the check
    above must skip it rather than resolving `node.module` (which is `None`
    for a bare `from . import x`).

    structural-only: same source-parsing helper as the RED fixture above —
    the false-positive-avoidance counterpart to it, not a distinct
    behavioural claim."""
    fixture = tmp_path / "pkg" / "fake_adapter.py"
    fixture.parent.mkdir(parents=True)
    (fixture.parent / "__init__.py").write_text("")
    fixture.write_text("from . import something\nfrom .sibling import other\n")

    source = fixture.read_text(encoding="utf-8")
    imported = _top_level_imports(source, fixture)
    assert not (imported & _NETWORK_CLIENT_MODULES)
