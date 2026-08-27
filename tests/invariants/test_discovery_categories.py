"""Fix 02 (docs/harness-fixes/02-discovery-categories.md) — the canonical
discovery-category registry. Every rule in `CANONICAL_CATEGORIES` is AST or
filesystem, never grep over raw text: each of the 13 filesystem/AST-based
categories gets a synthetic-tree test (plants exactly one instance under a
throwaway `tmp_path`, asserts discovery finds it) and an empty-tree test (no
false positives). `api_routes` and `authorization_decisions` cannot be
synthesized this way — FastAPI route registration is not parametrised by an
arbitrary filesystem root, only by the actual installed package — so they
get a non-vacuity guard against the REAL app instead, the same pattern
`test_read_then_write_atomicity.py::test_at_least_one_repository_module_is_
discovered_at_head` already uses for `repository_classes`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.invariants._discovery import CANONICAL_CATEGORIES


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# category -> {relative_path: content} planting exactly one instance of that
# category's shape under a synthetic tmp_path tree.
_ONE_INSTANCE_FIXTURES: dict[str, dict[str, str]] = {
    "page_routes": {
        "frontend/src/app/foo/page.tsx": "export default function Foo() { return null }\n",
    },
    "repository_classes": {
        "src/enterprise_support_agent/mod.py": (
            "import asyncpg\n\n"
            "class FooRepo:\n"
            "    async def get(self):\n"
            "        connection = await asyncpg.connect('x')\n"
        ),
    },
    "migrations": {
        "migrations/versions/0001_x.py": "revision = '0001'\n",
    },
    "persistent_entities": {
        "migrations/versions/0001_x.py": (
            "from alembic import op\n\n"
            "def upgrade():\n"
            "    op.create_table('widgets')\n"
        ),
    },
    "audit_events": {
        "src/enterprise_support_agent/mod.py": (
            "def do_thing():\n"
            "    write_audit_event(action='x')\n"
        ),
    },
    "status_enums": {
        "src/enterprise_support_agent/mod.py": (
            "from enum import Enum\n\n"
            "class Status(Enum):\n"
            "    A = 'a'\n"
        ),
    },
    "provider_adapters": {
        "src/enterprise_support_agent/ports/foo.py": (
            "from typing import Protocol\n\n"
            "class FooPort(Protocol):\n"
            "    def do(self) -> None: ...\n"
        ),
        "src/enterprise_support_agent/adapters/foo.py": (
            "from enterprise_support_agent.ports.foo import FooPort\n\n"
            "class FooAdapter(FooPort):\n"
            "    pass\n"
        ),
    },
    "background_jobs": {
        "src/enterprise_support_agent/foo_runner.py": "def run() -> None:\n    pass\n",
    },
    "scheduled_work": {
        "src/enterprise_support_agent/foo_scheduler.py": "def schedule() -> None:\n    pass\n",
    },
    "queue_consumers": {
        "src/enterprise_support_agent/foo_consumer.py": "def consume() -> None:\n    pass\n",
    },
    "cross_service_calls": {
        "src/enterprise_support_agent/mod.py": "import httpx\n\nclient = httpx.Client()\n",
    },
    "idempotency_boundaries": {
        "src/enterprise_support_agent/mod.py": (
            "def check_idempotency_key(idempotency_token: str) -> bool:\n"
            "    return True\n"
        ),
    },
    "provenance_flows": {
        "src/enterprise_support_agent/mod.py": "def build_provenance_record() -> None:\n    pass\n",
    },
}

# api_routes / authorization_decisions handled separately below.
assert set(_ONE_INSTANCE_FIXTURES) == set(CANONICAL_CATEGORIES) - {"api_routes", "authorization_decisions"}


@pytest.mark.parametrize("category", sorted(_ONE_INSTANCE_FIXTURES))
def test_discovers_the_one_synthesized_instance(tmp_path: Path, category: str) -> None:
    for rel, content in _ONE_INSTANCE_FIXTURES[category].items():
        _write(tmp_path, rel, content)

    discovered = CANONICAL_CATEGORIES[category](tmp_path)

    assert discovered, f"{category}: found nothing in a tree that plants exactly one instance"
    assert all(d.category == category for d in discovered)
    assert all(d.identifier for d in discovered)
    assert all(d.path for d in discovered)


@pytest.mark.parametrize("category", sorted(_ONE_INSTANCE_FIXTURES))
def test_empty_tree_yields_nothing(tmp_path: Path, category: str) -> None:
    discovered = CANONICAL_CATEGORIES[category](tmp_path)
    assert discovered == [], f"{category}: found {discovered} in a completely empty tree — false positive"


def test_status_enums_excludes_api_config_py(tmp_path: Path) -> None:
    """The one deliberate carve-out in the category table: `status_enums`
    excludes `api/config.py` (that file's `Environment`-style enums are
    config, not a state machine)."""
    _write(
        tmp_path,
        "src/enterprise_support_agent/api/config.py",
        "from enum import Enum\n\nclass Environment(Enum):\n    DEV = 'dev'\n",
    )
    discovered = CANONICAL_CATEGORIES["status_enums"](tmp_path)
    assert discovered == []


def test_queue_consumers_plain_redis_import_without_consume_is_not_a_false_positive(tmp_path: Path) -> None:
    """A bare `redis.asyncio` import used only for a ping (no `.consume(`/
    `.xread(` call site) must not count — this is the exact shape
    `src/enterprise_support_agent/api/routes/health.py` has at HEAD, and the
    reason the rule requires the consume/xread call, not just the import."""
    _write(
        tmp_path,
        "src/enterprise_support_agent/mod.py",
        "import redis.asyncio as redis_asyncio\n\nclient = redis_asyncio.from_url('x')\n",
    )
    discovered = CANONICAL_CATEGORIES["queue_consumers"](tmp_path)
    assert discovered == []


def test_canonical_categories_registry_has_exactly_the_fifteen_categories() -> None:
    assert set(CANONICAL_CATEGORIES) == {
        "api_routes",
        "page_routes",
        "repository_classes",
        "migrations",
        "persistent_entities",
        "audit_events",
        "authorization_decisions",
        "status_enums",
        "provider_adapters",
        "background_jobs",
        "scheduled_work",
        "queue_consumers",
        "cross_service_calls",
        "idempotency_boundaries",
        "provenance_flows",
    }


# --- api_routes / authorization_decisions: real-app non-vacuity guards -----


def test_api_routes_discovery_is_non_vacuous_against_the_real_app() -> None:
    from tests.invariants._discovery import discover_api_routes

    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_api_routes(repo_root)
    assert discovered, "discover_api_routes found 0 routes against the real app — discovery is broken"
    assert all(d.category == "api_routes" for d in discovered)


def test_authorization_decisions_discovery_is_non_vacuous_against_the_real_app() -> None:
    from tests.invariants._discovery import discover_authorization_decisions

    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_authorization_decisions(repo_root)
    assert discovered, "discover_authorization_decisions found 0 — discovery is broken"
    assert all(d.category == "authorization_decisions" for d in discovered)


def test_reachability_from_api_main_includes_repository_and_excludes_blueprint_stubs() -> None:
    """Fix 02 §3: reachability is computed, not asserted. `api/repository.py`
    and `api/routes/v1.py` are imported (transitively) by `api/main.py`'s
    `create_app()`; the blueprint-era adapter stubs (slack/email/voice
    adapters) and `orchestrator.py` are not — nothing in `create_app()`'s
    import graph reaches them (Phase 0's `create_app()` introduces no
    business routes that call into the orchestrator yet, per its own
    docstring)."""
    from tests.invariants._discovery import compute_reachable_modules

    repo_root = Path(__file__).resolve().parents[2]
    src_root = repo_root / "src"
    entry = src_root / "enterprise_support_agent" / "api" / "main.py"
    reachable = compute_reachable_modules(entry, src_root)

    assert "enterprise_support_agent/api/repository.py" in reachable
    assert "enterprise_support_agent/api/routes/v1.py" in reachable
    assert "enterprise_support_agent/api/tenancy.py" in reachable
    assert "enterprise_support_agent/adapters/interaction/slack_adapter.py" not in reachable
    assert "enterprise_support_agent/orchestrator.py" not in reachable
    assert "enterprise_support_agent/composition_root.py" not in reachable
