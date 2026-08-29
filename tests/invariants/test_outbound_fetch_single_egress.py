"""Static proof that there is exactly ONE outbound-egress path for a URL
(TASK-0014, `docs/specs/phase2-contracts.md` §14.1/§14.11: "That there is
exactly one egress point is proven structurally: no module under `src/`
opens an outbound socket outside the connector adapter").

AST over every module under `src/`: a module is an *egress site* if it
imports one of the network primitives below, or calls `open_connection` /
`getaddrinfo` / `create_connection`. Only the URL kernel's two egress
adapters may be egress sites — plus two pre-existing, deliberately
recorded exemptions (see `_LEGACY_EXEMPT`), because §14.11's "no module"
was written about URL fetching and this repo already had one operator-
configured infra socket and one `gethostname()` call when §14 landed.
Recording them here, with the reason, is the honest form of that claim;
widening the rule to "anything under adapters/" would not be.

Non-vacuity first (EXP-0006): a scan returning zero results is not a
passing proof, it is an untested claim. The single test below asserts,
in order, (1) that the scan discovers the kernel's egress adapters at
all, (2) that nothing else is an egress site, (3) that the two legacy
exemptions are still the narrow things they were exempted for, and (4)
against a synthetic module it writes itself, that the detector actually
flags a violation rather than passing on any input.
"""
from __future__ import annotations

import ast
from pathlib import Path

from ._discovery import _iter_source_files

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"

# Import names that mean "this module can speak to the network itself".
_EGRESS_LIBRARIES = frozenset({"socket", "ssl", "httpx", "requests", "urllib3", "http"})
# Call names that open a connection or resolve a name, however imported.
_EGRESS_CALLS = frozenset({"open_connection", "getaddrinfo", "create_connection"})

# The URL security kernel's egress boundary (§14.1): the connector opens
# the socket, the resolver performs the lookup. `safe_http_fetcher.py` is
# listed as permitted because it owns the HTTP/1.1 layer, but it is
# deliberately NOT an egress site today — it speaks only through the
# injected `Connector`/`Resolver`, which is why the assertion below
# requires the other two to be discovered and does not require this one.
_KERNEL_EGRESS = frozenset(
    {
        "adapters/knowledge/url_connector_socket.py",
        "adapters/knowledge/url_resolver_system.py",
        "adapters/knowledge/safe_http_fetcher.py",
    }
)
_KERNEL_EGRESS_REQUIRED = frozenset(
    {
        "adapters/knowledge/url_connector_socket.py",
        "adapters/knowledge/url_resolver_system.py",
    }
)

# Pre-existing egress sites, exempt with a stated reason — neither fetches
# a URL, and neither takes a host from tenant input.
_LEGACY_EXEMPT = {
    # TASK-0012 §13.5: ClamAV INSTREAM to the operator-configured
    # KNOWLEDGE_CLAMD_HOST/PORT. A fixed infrastructure endpoint from
    # `Settings`, never a URL a tenant named.
    "adapters/knowledge/malware_scanner_clamd.py",
    # `socket.gethostname()` only, to label a worker's job lease. Pinned
    # narrowly by the third assertion below.
    "knowledge/ingestion_worker.py",
}


def _egress_names(tree: ast.AST) -> set[str]:
    """The egress libraries `tree` imports plus the egress calls it makes.
    Import forms covered: `import socket`, `import http.client`,
    `from ssl import ...`, `from asyncio import open_connection`."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in _EGRESS_LIBRARIES:
                    found.add(top)
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in _EGRESS_LIBRARIES:
                found.add(top)
            for alias in node.names:
                if alias.name in _EGRESS_CALLS:
                    found.add(alias.name)
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in _EGRESS_CALLS:
                found.add(name)
    return found


def _egress_sites(root: Path) -> dict[str, set[str]]:
    """path (relative to `root`) -> the egress names it uses, for every
    module under `root`."""
    sites: dict[str, set[str]] = {}
    for path in _iter_source_files(root):
        found = _egress_names(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        if found:
            sites[str(path.relative_to(root))] = found
    return sites


def _socket_attributes_used(path: Path) -> set[str]:
    """Every `socket.<attr>` attribute name `path` reads — the narrow pin
    for the `gethostname()`-only exemption."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "socket"
    }


def test_no_module_under_src_opens_an_outbound_socket_outside_the_connector(
    tmp_path: Path,
) -> None:
    """structural-only: AST scan over all of `src/`, same class as every
    other static invariant here (contrast the LIVE half, `tests/api/
    test_safe_http_fetcher.py`, which drives a real socket to a local
    origin). §14.1: "There is exactly one outbound-egress component" — a
    second module that opens a socket is a second egress path, and the
    whole SSRF posture of §14 is that the address the policy approved and
    the address the socket reaches are the same value."""
    sites = _egress_sites(SRC_ROOT)

    # (1) Non-vacuity (EXP-0006): the kernel's egress adapters must
    # actually be discovered, or every assertion below passes on a tree
    # that deleted them.
    assert sites, "no egress site found anywhere under src/ -- the scan is vacuous"
    missing = _KERNEL_EGRESS_REQUIRED - set(sites)
    assert not missing, f"the URL kernel's egress adapters were not discovered as egress sites: {sorted(missing)}"

    # (2) The rule itself.
    violations = {
        path: names
        for path, names in sites.items()
        if path not in _KERNEL_EGRESS and path not in _LEGACY_EXEMPT
    }
    assert not violations, (
        "outbound network primitives used outside the URL kernel's egress adapters "
        f"{sorted(_KERNEL_EGRESS)} (legacy exemptions: {sorted(_LEGACY_EXEMPT)}): {violations}"
    )

    # (3) The `gethostname()`-only exemption is still only that — an
    # `ingestion_worker.py` that grew a `socket.create_connection` would
    # otherwise ride in on its own exemption.
    worker_attrs = _socket_attributes_used(SRC_ROOT / "knowledge" / "ingestion_worker.py")
    assert worker_attrs == {"gethostname"}, (
        f"knowledge/ingestion_worker.py is exempt only for socket.gethostname(), got {sorted(worker_attrs)}"
    )

    # (4) RED-case fixture (EXP-0006): a synthetic module under `tmp_path`,
    # never the real source tree, proving the detector flags a violation
    # rather than passing on any input.
    fixture_root = tmp_path / "src"
    (fixture_root / "adapters" / "knowledge").mkdir(parents=True)
    rogue = fixture_root / "adapters" / "knowledge" / "rogue_crawler.py"
    rogue.write_text(
        "import asyncio\n\n"
        "async def fetch(host, port):\n"
        "    return await asyncio.open_connection(host, port)\n",
        encoding="utf-8",
    )
    fixture_sites = _egress_sites(fixture_root)
    assert fixture_sites == {"adapters/knowledge/rogue_crawler.py": {"open_connection"}}, (
        f"the detector must flag a synthetic second egress path, got {fixture_sites}"
    )
    assert "adapters/knowledge/rogue_crawler.py" not in _KERNEL_EGRESS | _LEGACY_EXEMPT
