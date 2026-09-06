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

TASK-0015 adds a THIRD, differently-shaped allowance: `_CONTRACT_EXEMPT`,
§14.12's narrowly pinned exemption for the `openai_compatible` embedding
adapter. It is kept separate from `_LEGACY_EXEMPT` on purpose — one set
means "predates the rule", the other means "the contract was written to
permit exactly this" — and it carries its own non-vacuity assertion,
because an exemption naming a module that no longer exists reads as a
granted allowance while silently covering nothing.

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
import socket
from pathlib import Path

import pytest

from enterprise_support_agent.knowledge.url.canonical import resolve_relative

from ._discovery import _iter_source_files

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"

# Import names that mean "this module can speak to the network itself".
_EGRESS_LIBRARIES = frozenset({"socket", "ssl", "httpx", "requests", "urllib3", "http"})
# Review defect D2: the standard library's other front door. `urllib` as a
# top-level name cannot go in `_EGRESS_LIBRARIES` — `urllib.parse` is pure
# string work that `knowledge/url/canonical.py` legitimately uses — so the
# submodule is matched by its FULL dotted name instead. `urlopen` follows
# redirects and honours proxy environment variables by default, so a single
# call to it defeats §14.3 and §14.4 at once while importing no socket.
_EGRESS_SUBMODULES = frozenset({"urllib.request"})
# Call names that open a connection or resolve a name, however imported.
_EGRESS_CALLS = frozenset({"open_connection", "getaddrinfo", "create_connection", "urlopen"})
# Names that are egress ONLY when imported from `_EGRESS_SUBMODULES`.
# `Request` is deliberately not a global name check: `fastapi`'s `Request`
# is imported all over `api/`, and a detector that flagged it would have to
# be silenced with exemptions that hide the thing it exists to find.
_EGRESS_SUBMODULE_NAMES = frozenset({"urlopen", "Request"})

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

# §14.12 (TASK-0015, DEC-04): the openai_compatible embedding adapter.
# Deliberately separate from `_LEGACY_EXEMPT` above — this one is not
# legacy, it is a contract-granted exemption, and collapsing the two
# would lose the distinction between "predates the rule" and "the rule
# was written to permit this".
#
# What earns it, and what would revoke it: ONE module, ONE destination,
# and that destination comes from `Settings` alone — no tenant, crawled
# page, crawl_config, uploaded file or request body can reach it
# (pinned by tests/api/test_embedding_provider_selection.py::
# test_the_adapter_is_constructed_only_from_settings, which fails if the
# adapter is ever constructed outside select_embedding_provider).
# `follow_redirects=False` and `trust_env=False` are asserted in
# tests/api/test_embedding_openai_compatible.py — without them an
# env-configured destination becomes an attacker-chosen one on the first
# 302, which is exactly the guarantee TASK-0014 makes.
_CONTRACT_EXEMPT = {
    "adapters/knowledge/embedding_openai_compatible.py",
}


def _egress_names(tree: ast.AST) -> set[str]:
    """The egress libraries `tree` imports plus the egress calls it makes.
    Import forms covered: `import socket`, `import http.client`,
    `from ssl import ...`, `from asyncio import open_connection`."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _EGRESS_SUBMODULES:
                    found.add(alias.name)
                elif alias.name.split(".")[0] in _EGRESS_LIBRARIES:
                    found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module in _EGRESS_SUBMODULES:
                found.add(module)
                found |= {a.name for a in node.names if a.name in _EGRESS_SUBMODULE_NAMES}
            elif module.split(".")[0] in _EGRESS_LIBRARIES:
                found.add(module.split(".")[0])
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
        if path not in _KERNEL_EGRESS
        and path not in _LEGACY_EXEMPT
        and path not in _CONTRACT_EXEMPT
    }
    assert not violations, (
        "outbound network primitives used outside the URL kernel's egress adapters "
        f"{sorted(_KERNEL_EGRESS)} (legacy exemptions: {sorted(_LEGACY_EXEMPT)}; "
        f"§14.12 contract exemptions: {sorted(_CONTRACT_EXEMPT)}): {violations}"
    )

    # (2b) Non-vacuity for the §14.12 exemption itself (EXP-0006). An
    # exemption that covers nothing is worse than no exemption: it reads
    # as a granted allowance while the module it named has been renamed
    # or deleted, so the next module to take that path inherits silence.
    assert _CONTRACT_EXEMPT <= set(sites), (
        "the §14.12 contract exemption names module(s) that are not egress sites under src/ at "
        f"all: {sorted(_CONTRACT_EXEMPT - set(sites))} — remove the exemption or fix the path"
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
    # Review defect D2: the standard library's OTHER front door. A module
    # reaching the network through `urllib.request` imports no socket and
    # calls none of the three asyncio/socket entry points, so the original
    # detector waved it straight through — and `urlopen` follows redirects
    # and honours proxy env by default, which is every §14.3/§14.4 rule at
    # once. `urllib.parse` stays allowed: it is pure string work, and
    # `canonical.py` uses it.
    rogue_urllib = fixture_root / "adapters" / "knowledge" / "rogue_urllib.py"
    rogue_urllib.write_text(
        "import urllib.parse\nimport urllib.request\n\n"
        "def fetch(url):\n"
        "    return urllib.request.urlopen(urllib.parse.quote(url)).read()\n",
        encoding="utf-8",
    )
    rogue_from = fixture_root / "adapters" / "knowledge" / "rogue_from_import.py"
    rogue_from.write_text(
        "from urllib.request import Request, urlopen\n\n"
        "def fetch(url):\n"
        "    return urlopen(Request(url)).read()\n",
        encoding="utf-8",
    )
    fixture_sites = _egress_sites(fixture_root)
    assert set(fixture_sites) == {
        "adapters/knowledge/rogue_crawler.py",
        "adapters/knowledge/rogue_urllib.py",
        "adapters/knowledge/rogue_from_import.py",
    }, f"the detector must flag every synthetic second egress path, got {sorted(fixture_sites)}"
    assert fixture_sites["adapters/knowledge/rogue_crawler.py"] == {"open_connection"}
    assert "urllib.request" in fixture_sites["adapters/knowledge/rogue_urllib.py"]
    assert "urllib.request" in fixture_sites["adapters/knowledge/rogue_from_import.py"]
    assert not set(fixture_sites) & (_KERNEL_EGRESS | _LEGACY_EXEMPT | _CONTRACT_EXEMPT)


def test_urllib_parse_is_not_mistaken_for_an_egress_import(tmp_path: Path) -> None:
    """The other half of D2's rule, asserted separately because a
    detector that flagged `urllib.parse` would be quietly unusable: it
    would fail on `knowledge/url/canonical.py`, whose `urljoin` is pure
    string work, and the obvious "fix" would be to allowlist that module
    — putting a URL-kernel file on the egress allowlist for a reason that
    has nothing to do with egress."""
    fixture_root = tmp_path / "src"
    (fixture_root / "knowledge" / "url").mkdir(parents=True)
    innocent = fixture_root / "knowledge" / "url" / "canonical_like.py"
    innocent.write_text(
        "from urllib.parse import urljoin, urlsplit\n\n"
        "def join(base, loc):\n"
        "    return urljoin(base, loc) + urlsplit(base).path\n",
        encoding="utf-8",
    )
    assert _egress_sites(fixture_root) == {}, "urllib.parse is string work, not egress"


def test_resolve_relative_urljoin_does_no_egress_at_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The behavioural half of the pair above. The structural test proves
    the DETECTOR does not mistake `urllib.parse` for egress; this one
    proves the claim that rule rests on — that `canonical.resolve_relative`,
    the one URL-kernel function that actually calls `urllib.parse.urljoin`,
    resolves a `Location:` header at RUNTIME without opening a socket or
    resolving a name. A marker instead of this test would have asserted
    "no runtime path exists to test against", which is false: this path is
    real, offline, and is exactly what §14.3/§14.4 depend on.

    Every documented egress primitive is replaced with a raiser rather
    than asserting on a mock's call count: a call through ANY of them
    fails the test loudly at the call site, including one made from deep
    inside `canonicalise`'s IDNA handling.
    """

    def _forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError(
            "resolve_relative opened the network; urljoin must be pure string work"
        )

    for primitive in ("socket", "create_connection", "getaddrinfo", "gethostbyname"):
        monkeypatch.setattr(socket, primitive, _forbidden)

    # A relative Location against an http(s) base: real RFC 3986 §5.3 work,
    # dot-segments included, then the full canonicalise pipeline.
    assert (
        resolve_relative("https://example.com/docs/a/b", "../c?q=1")
        == "https://example.com/docs/c?q=1"
    )
    # An absolute Location replaces the base entirely.
    assert (
        resolve_relative("https://example.com/docs/a", "https://other.example/z")
        == "https://other.example/z"
    )
