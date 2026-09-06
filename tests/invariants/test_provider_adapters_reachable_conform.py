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
        # TASK-0015 (§15.11, DEC-04): select_embedding_provider now
        # resolves to one of TWO adapters, so the openai_compatible one
        # is reachable from create_app() exactly as the deterministic one
        # is — see
        # test_openai_compatible_embedding_provider_conforms_to_embedding_provider_signatures
        # below.
        "OpenAiCompatibleEmbeddingProvider -> EmbeddingProvider",
        # TASK-0004 c2: routes/knowledge.py's train_source handler
        # constructs both of these per request (InlineIngestionRunner
        # wraps FixedWindowChunkingStrategy + the embedding provider),
        # making them reachable from create_app() for the first time —
        # see test_fixed_window_chunking_strategy_conforms_to_chunking_strategy_signatures
        # and test_inline_ingestion_runner_conforms_to_knowledge_ingestion_signatures below.
        "FixedWindowChunkingStrategy -> ChunkingStrategy",
        "InlineIngestionRunner -> KnowledgeIngestion",
        # TASK-0011 group (c): `api/main.py`'s `_lifespan` now constructs
        # `LocalBlobStore` (`app.state.blob_store`), making both it and
        # its `open_write`'s yielded `_LocalBlobWriter` reachable from
        # `create_app()` for the first time — see
        # test_local_blob_store_conforms_to_blob_store_signatures and
        # test_local_blob_writer_conforms_to_blob_writer_signatures below.
        "LocalBlobStore -> BlobStore",
        "_LocalBlobWriter -> BlobWriter",
        # TASK-0012 (§13.4/§13.5, in-task correction): `routes/knowledge.py`'s
        # `train_source` handler now calls `malware_scanner_for(settings)`
        # for a `source_type = 'file'` train job (mirroring the worker's own
        # WorkerDeps construction) — `malware_scanner_none.py` imports BOTH
        # adapters (it dispatches between them), so both become reachable
        # from `create_app()` here, even though only ONE is ever actually
        # instantiated for a given `Settings.knowledge_malware_scanner`. See
        # test_none_malware_scanner_conforms_to_malware_scanner_signatures
        # and test_clamd_malware_scanner_conforms_to_malware_scanner_signatures
        # below.
        "NoneMalwareScanner -> MalwareScanner",
        "ClamdMalwareScanner -> MalwareScanner",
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


def test_openai_compatible_embedding_provider_conforms_to_embedding_provider_signatures() -> None:
    """TASK-0015 (§15.11, DEC-04): the second `EmbeddingProvider` became
    reachable from `create_app()` through the same
    `select_embedding_provider` call site (`api/main.py`,
    `knowledge/ingestion_worker.py`) — same pattern as the deterministic
    check above, for the newly-wired adapter.

    Structural typing means nothing checks this at the seam: the
    Protocol is satisfied by shape, so a signature that drifts apart from
    `EmbeddingProvider` fails only when a real embed runs in a real
    deployment, which for this adapter means production."""
    embedding_path = (
        SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "embedding_openai_compatible.py"
    )
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "knowledge_ingestion.py"

    adapter_tree = ast.parse(embedding_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(
        n
        for n in adapter_tree.body
        if isinstance(n, ast.ClassDef) and n.name == "OpenAiCompatibleEmbeddingProvider"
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
        assert name in adapter_methods, (
            f"OpenAiCompatibleEmbeddingProvider is missing {name}(...) from EmbeddingProvider"
        )
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"OpenAiCompatibleEmbeddingProvider.{name} has a different parameter count than "
            f"EmbeddingProvider.{name} — the name matches but the signature doesn't"
        )

    # Same reasoning as the deterministic check: `dimensions` is a
    # class-level annotation on the Protocol, so ast sees an AnnAssign
    # rather than a FunctionDef and it is checked separately. The adapter
    # assigns it in __init__ AND annotates it at class level for exactly
    # this reason.
    adapter_field_names = {
        n.target.id
        for n in adapter_cls.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    }
    assert "dimensions" in adapter_field_names, (
        "OpenAiCompatibleEmbeddingProvider is missing the `dimensions` field"
    )


def test_fixed_window_chunking_strategy_conforms_to_chunking_strategy_signatures() -> None:
    """TASK-0004 c2: `FixedWindowChunkingStrategy` became reachable from
    `create_app()` via `routes/knowledge.py`'s `train_source` handler,
    which constructs one per request — same pattern as the two checks
    above, for this newly-wired adapter.

    structural-only: same reason as
    test_seeded_identity_provider_conforms_to_identity_provider_signatures
    and test_deterministic_embedding_provider_conforms_to_embedding_provider_signatures
    above — a signature-shape AST comparison against a Protocol, no
    runtime call. The actual runtime behavior (chunk() actually
    windowing text correctly) is exercised elsewhere
    (adapters/knowledge/tests for FixedWindowChunkingStrategy and
    tests/api/test_ingestion_activation.py's infra suite), this test's
    only job is catching a signature drift the reachability floor above
    would otherwise silently absorb."""
    adapter_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "chunking_fixed_window.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "knowledge_ingestion.py"

    adapter_tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(
        n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "FixedWindowChunkingStrategy"
    )
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "ChunkingStrategy")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "ChunkingStrategy Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"FixedWindowChunkingStrategy is missing {name}(...) from ChunkingStrategy"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"FixedWindowChunkingStrategy.{name} has a different parameter count than "
            f"ChunkingStrategy.{name} — the name matches but the signature doesn't"
        )


def test_inline_ingestion_runner_conforms_to_knowledge_ingestion_signatures() -> None:
    """TASK-0004 c2: `InlineIngestionRunner` became reachable from
    `create_app()` the same way, via `routes/knowledge.py`'s
    `train_source` handler.

    structural-only: same reason as the chunking-strategy check directly
    above — a signature-shape AST comparison, no runtime call. Runtime
    behavior (the pipeline actually running end to end, the CAS actually
    activating) is exercised by tests/api/test_knowledge_sources.py's
    HTTP-level train tests and tests/api/test_ingestion_activation.py's
    infra suite."""
    adapter_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "ingestion_runner.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "knowledge_ingestion.py"

    adapter_tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(
        n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "InlineIngestionRunner"
    )
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "KnowledgeIngestion")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "KnowledgeIngestion Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"InlineIngestionRunner is missing {name}(...) from KnowledgeIngestion"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"InlineIngestionRunner.{name} has a different parameter count than "
            f"KnowledgeIngestion.{name} — the name matches but the signature doesn't"
        )


def test_local_blob_store_conforms_to_blob_store_signatures() -> None:
    """TASK-0011 group (c): `LocalBlobStore` became reachable from
    `create_app()` via `api/main.py`'s `_lifespan` — same pattern as the
    checks above, for this newly-wired adapter.

    structural-only: a signature-shape AST comparison against a Protocol,
    no runtime call — same reasoning as
    test_fixed_window_chunking_strategy_conforms_to_chunking_strategy_signatures
    above. Runtime behavior (streamed writes, containment checks,
    idempotent delete) is exercised by `tests/api/
    test_knowledge_upload_download.py` and this adapter's own tests
    (TASK-0011 group (b))."""
    adapter_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "blob_store_local.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "blob_store.py"

    adapter_tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "LocalBlobStore")
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "BlobStore")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "BlobStore Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"LocalBlobStore is missing {name}(...) from BlobStore"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"LocalBlobStore.{name} has a different parameter count than "
            f"BlobStore.{name} — the name matches but the signature doesn't"
        )
        # §12.9/§12.2: no method on this port may return `bytes` -- pinned
        # here too, not just on the Protocol itself, so a future adapter
        # method that quietly widens past the Protocol's own signature
        # can't reintroduce a whole-object read.
        returns = adapter_methods[name].returns
        if returns is not None:
            rendered = ast.unparse(returns)
            assert rendered != "bytes", f"LocalBlobStore.{name} must not return bytes"


def test_none_malware_scanner_conforms_to_malware_scanner_signatures() -> None:
    """TASK-0012: `NoneMalwareScanner` became reachable from `create_app()`
    via `routes/knowledge.py`'s `train_source` handler, which calls
    `malware_scanner_for(settings)` for a file-source train job.

    structural-only: a signature-shape AST comparison against a Protocol,
    no runtime call — same reasoning as
    test_local_blob_store_conforms_to_blob_store_signatures above. Runtime
    behavior (`scan` always returning `skipped`) is exercised by
    `tests/api/test_knowledge_file_processing.py`'s none-scanner proof."""
    adapter_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "malware_scanner_none.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "malware_scanner.py"

    adapter_tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "NoneMalwareScanner")
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "MalwareScanner")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "MalwareScanner Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"NoneMalwareScanner is missing {name}(...) from MalwareScanner"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"NoneMalwareScanner.{name} has a different parameter count than "
            f"MalwareScanner.{name} — the name matches but the signature doesn't"
        )


def test_clamd_malware_scanner_conforms_to_malware_scanner_signatures() -> None:
    """TASK-0012: `ClamdMalwareScanner` became reachable the same way —
    `malware_scanner_none.py` imports it to dispatch on
    `Settings.knowledge_malware_scanner`, so it is reachable from
    `create_app()` even on a deployment that never selects `clamd`.

    structural-only: same reasoning as
    test_none_malware_scanner_conforms_to_malware_scanner_signatures
    directly above — a signature-shape AST comparison, no runtime call
    (running one against a real `clamd` needs the compose `clamd`
    profile, out of this task's scope fence)."""
    adapter_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "malware_scanner_clamd.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "malware_scanner.py"

    adapter_tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "ClamdMalwareScanner")
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "MalwareScanner")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "MalwareScanner Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"ClamdMalwareScanner is missing {name}(...) from MalwareScanner"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"ClamdMalwareScanner.{name} has a different parameter count than "
            f"MalwareScanner.{name} — the name matches but the signature doesn't"
        )


def test_local_blob_writer_conforms_to_blob_writer_signatures() -> None:
    """TASK-0011 group (c): `_LocalBlobWriter` (yielded by `LocalBlobStore.
    open_write`) became reachable the same way.

    structural-only: same reasoning as
    test_local_blob_store_conforms_to_blob_store_signatures directly
    above."""
    adapter_path = SRC_ROOT / "enterprise_support_agent" / "adapters" / "knowledge" / "blob_store_local.py"
    ports_path = SRC_ROOT / "enterprise_support_agent" / "ports" / "blob_store.py"

    adapter_tree = ast.parse(adapter_path.read_text(encoding="utf-8"))
    port_tree = ast.parse(ports_path.read_text(encoding="utf-8"))

    adapter_cls = next(n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == "_LocalBlobWriter")
    port_cls = next(n for n in port_tree.body if isinstance(n, ast.ClassDef) and n.name == "BlobWriter")

    adapter_methods = {n.name: n for n in adapter_cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    port_methods = {
        n.name: n
        for n in port_cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    assert port_methods, "BlobWriter Protocol has no public methods to verify against"
    for name, port_fn in port_methods.items():
        assert name in adapter_methods, f"_LocalBlobWriter is missing {name}(...) from BlobWriter"
        assert _method_arity(adapter_methods[name]) == _method_arity(port_fn), (
            f"_LocalBlobWriter.{name} has a different parameter count than "
            f"BlobWriter.{name} — the name matches but the signature doesn't"
        )
