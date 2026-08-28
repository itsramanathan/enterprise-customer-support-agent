"""INV-PROVIDER-0001's proof. Fix 02b: `provider_adapters` (fix 02) went
from present: false to present: true once discovery learned to see
duck-typed conformance (docs/harness-fixes/02-discovery-categories.md §3's
disposition rule, applied here for the first time). Of the 24 discovered
(class, port) pairs, exactly one — `SeededIdentityProvider ->
IdentityProvider` — is reachable from `create_app()` (via
`select_identity_provider`, called in `api/main.py`); the other 23 are
blueprint-era adapter stubs (Slack/email/voice/etc.) nothing wires up yet.

This is the "reachable ⇒ write the covering invariant" half of the
disposition rule, proven two ways:

1. A sanity floor (the same pattern `test_route_authz.py`'s
   `assert len(routes) == 17` already uses in this repo): the reachable
   set is asserted to equal EXACTLY today's known instance. A newly-wired
   reachable adapter changes that set and fails this test until a human
   extends the conformance check below for it and updates the floor — the
   property that stops a new instance being silently absorbed into
   "already accounted for" without gaining its own real proof.
2. A stricter structural check than discovery's own name-superset match:
   every method `SeededIdentityProvider` shares with the `IdentityProvider`
   Protocol must have a compatible parameter count, not just the same
   name — catching a signature mismatch discovery's coarser check alone
   would miss.

The 23 unreachable pairs are NOT the concern of this invariant — they are
blueprint stubs, out of scope until something actually wires one up (at
which point it becomes reachable, this test's floor assertion fails, and
that failure is exactly the signal to extend coverage).
"""
from __future__ import annotations

import ast
from pathlib import Path

from ._discovery import compute_reachable_modules, discover_provider_adapters

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"


def _reachable_provider_adapters() -> list:
    reachable = compute_reachable_modules(SRC_ROOT / "enterprise_support_agent" / "api" / "main.py", SRC_ROOT)
    out = []
    for d in discover_provider_adapters(REPO_ROOT):
        try:
            rel_to_src = str(Path(d.path).relative_to("src"))
        except ValueError:
            continue
        if rel_to_src in reachable:
            out.append(d)
    return out


def test_provider_adapters_category_is_non_vacuous() -> None:
    assert discover_provider_adapters(REPO_ROOT), "discover_provider_adapters found nothing at HEAD"


def test_reachable_provider_adapters_are_exactly_the_known_floor() -> None:
    reachable = _reachable_provider_adapters()
    identifiers = {d.identifier for d in reachable}
    assert identifiers == {
        "SeededIdentityProvider -> IdentityProvider",
        "DeterministicEmbeddingProvider -> EmbeddingProvider",
    }, (
        f"reachable provider_adapters set changed: {identifiers}. A new adapter is now "
        "wired into create_app() — extend this invariant's conformance check for it "
        "(see test_seeded_identity_provider_conforms_to_identity_provider_signatures for "
        "the pattern), then update this floor assertion."
    )


def _method_arity(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    return len(fn.args.args) + len(fn.args.kwonlyargs)


def test_seeded_identity_provider_conforms_to_identity_provider_signatures() -> None:
    identity_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "platform" / "identity.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "identity_provider.py"

    adapter_tree = ast.parse(identity_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(
        n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "SeededIdentityProvider"
    )
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "IdentityProvider")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "IdentityProvider Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"SeededIdentityProvider is missing {name}(...) from IdentityProvider"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"SeededIdentityProvider.{name} has a different parameter count than "
            f"IdentityProvider.{name} — the name matches but the signature doesn't"
        )


def test_deterministic_embedding_provider_conforms_to_embedding_provider_signatures() -> None:
    """TASK-0004 c1: `DeterministicEmbeddingProvider` became reachable
    from `create_app()` via `select_embedding_provider`
    (`api/main.py`) — same pattern as the seeded-identity-provider check
    above, for the newly-wired adapter."""
    embedding_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "embedding_deterministic.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "knowledge_ingestion.py"

    adapter_tree = ast.parse(embedding_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(
        n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "DeterministicEmbeddingProvider"
    )
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "EmbeddingProvider")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "EmbeddingProvider Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"DeterministicEmbeddingProvider is missing {name}(...) from EmbeddingProvider"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"DeterministicEmbeddingProvider.{name} has a different parameter count than "
            f"EmbeddingProvider.{name} — the name matches but the signature doesn't"
        )

    # `dimensions` is a plain attribute, not a method — the Protocol
    # declares it as `dimensions: int` (a class-level annotation), which
    # ast picks up as an ast.AnnAssign, not a FunctionDef, so it's checked
    # separately here rather than folded into the method loop above.
    adapter_field_names = {
        n.target.id
        for n in adapter_cls.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    }
    assert "dimensions" in adapter_field_names, "DeterministicEmbeddingProvider is missing the `dimensions` field"
