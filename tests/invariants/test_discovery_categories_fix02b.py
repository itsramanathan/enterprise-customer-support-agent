"""Fix 02b (review of fix 02) — two discovery rules were blind, and the gap
was the RULE, not the repo:

`provider_adapters` only matched explicit class inheritance
(`class FooAdapter(FooPort):`), but Python's `Protocol` is structurally
typed — every adapter in this repo actually satisfies its port by public
method superset, never by declaring the base class. `persistent_entities`
only matched `op.create_table(...)`, but every migration in this repo
creates tables via raw `op.execute("CREATE TABLE ...")` SQL. Both
categories were declared `present: false` — the exact vacuous-discovery
failure fix 02 exists to close.
"""
from __future__ import annotations

from pathlib import Path

from tests.invariants._discovery import (
    discover_persistent_entities,
    discover_provider_adapters,
    discover_queue_consumers,
)


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# --- provider_adapters: duck-typing ------------------------------------------


def test_duck_typed_adapter_with_no_explicit_base_is_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/enterprise_support_agent/ports/foo.py",
        "from typing import Protocol\n\n"
        "class FooPort(Protocol):\n"
        "    def do(self) -> None: ...\n"
        "    def undo(self) -> None: ...\n",
    )
    _write(
        tmp_path,
        "src/enterprise_support_agent/adapters/foo.py",
        "class FooAdapter:\n" "    def do(self) -> None:\n" "        pass\n\n" "    def undo(self) -> None:\n" "        pass\n",
    )
    discovered = discover_provider_adapters(tmp_path)
    assert any(d.identifier == "FooAdapter -> FooPort" for d in discovered)


def test_explicit_inheritance_still_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/enterprise_support_agent/ports/foo.py",
        "from typing import Protocol\n\nclass FooPort(Protocol):\n    def do(self) -> None: ...\n",
    )
    _write(
        tmp_path,
        "src/enterprise_support_agent/adapters/foo.py",
        "from enterprise_support_agent.ports.foo import FooPort\n\nclass FooAdapter(FooPort):\n    pass\n",
    )
    discovered = discover_provider_adapters(tmp_path)
    assert any(d.identifier == "FooAdapter -> FooPort" for d in discovered)


def test_duck_typed_class_missing_one_port_method_is_not_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/enterprise_support_agent/ports/foo.py",
        "from typing import Protocol\n\n"
        "class FooPort(Protocol):\n"
        "    def do(self) -> None: ...\n"
        "    def undo(self) -> None: ...\n",
    )
    _write(
        tmp_path,
        "src/enterprise_support_agent/adapters/foo.py",
        "class PartialFooAdapter:\n    def do(self) -> None:\n        pass\n",
    )
    discovered = discover_provider_adapters(tmp_path)
    assert not any(d.identifier == "PartialFooAdapter -> FooPort" for d in discovered)


def test_provider_adapters_discovery_is_non_vacuous_against_the_real_repo() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_provider_adapters(repo_root)
    assert discovered, "duck-typed adapters exist in this repo but discover_provider_adapters found none"


def test_provider_adapters_finds_seeded_identity_provider() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_provider_adapters(repo_root)
    identifiers = {d.identifier for d in discovered}
    assert "SeededIdentityProvider -> IdentityProvider" in identifiers


# --- persistent_entities: raw CREATE TABLE -----------------------------------


def test_op_execute_create_table_plain_is_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "migrations/versions/0001_x.py",
        "from alembic import op\n\ndef upgrade():\n    op.execute('CREATE TABLE widgets (id int)')\n",
    )
    discovered = discover_persistent_entities(tmp_path)
    assert any(d.identifier == "widgets" for d in discovered)


def test_op_execute_create_table_if_not_exists_is_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "migrations/versions/0001_x.py",
        "from alembic import op\n\ndef upgrade():\n    op.execute('CREATE TABLE IF NOT EXISTS widgets (id int)')\n",
    )
    discovered = discover_persistent_entities(tmp_path)
    assert any(d.identifier == "widgets" for d in discovered)


def test_op_execute_create_table_concatenated_string_is_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "migrations/versions/0001_x.py",
        "from alembic import op\n\n"
        "def upgrade():\n"
        "    op.execute(\n"
        "        'CREATE TABLE '\n"
        "        'IF NOT EXISTS widgets (id int)'\n"
        "    )\n",
    )
    discovered = discover_persistent_entities(tmp_path)
    assert any(d.identifier == "widgets" for d in discovered)


def test_op_create_table_call_still_discovered(tmp_path: Path) -> None:
    """Regression: the original `op.create_table(...)` rule must keep
    working alongside the new `op.execute(...)` rule."""
    _write(
        tmp_path,
        "migrations/versions/0001_x.py",
        "from alembic import op\n\ndef upgrade():\n    op.create_table('widgets')\n",
    )
    discovered = discover_persistent_entities(tmp_path)
    assert any(d.identifier == "widgets" for d in discovered)


def test_persistent_entities_discovery_is_non_vacuous_against_the_real_repo() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_persistent_entities(repo_root)
    assert discovered, "migrations create tables via raw SQL but discover_persistent_entities found none"


# --- queue_consumers: Postgres-table consumer (fix 10d) ---------------------
#
# TASK-0010 group (d): `claim_next_job`'s `FOR UPDATE SKIP LOCKED` (`api/
# repository.py`) is a queue consumer that uses a table as the queue
# instead of a broker — the rule was blind to it the same way fix 02b's
# two rules above were blind to this repo's actual shape.


def test_skip_locked_call_site_is_discovered_as_a_queue_consumer(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/enterprise_support_agent/api/repository.py",
        "async def claim(self, connection):\n"
        "    await connection.fetchrow(\n"
        "        'SELECT id FROM ingestion_jobs FOR UPDATE SKIP LOCKED LIMIT 1'\n"
        "    )\n",
    )
    discovered = discover_queue_consumers(tmp_path)
    assert any(d.category == "queue_consumers" and "SKIP LOCKED" in d.identifier for d in discovered)


def test_skip_locked_mentioned_only_in_a_module_docstring_is_not_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/enterprise_support_agent/api/repository.py",
        '"""This module claims rows using FOR UPDATE SKIP LOCKED."""\n'
        "async def claim(self, connection):\n"
        "    pass\n",
    )
    discovered = discover_queue_consumers(tmp_path)
    assert not any("SKIP LOCKED" in d.identifier for d in discovered)


def test_skip_locked_mentioned_only_in_a_function_docstring_is_not_discovered(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/enterprise_support_agent/api/repository.py",
        "async def claim(self, connection):\n"
        '    """Claims a row via FOR UPDATE SKIP LOCKED."""\n'
        "    pass\n",
    )
    discovered = discover_queue_consumers(tmp_path)
    assert not any("SKIP LOCKED" in d.identifier for d in discovered)


def test_queue_consumers_discovery_is_non_vacuous_against_the_real_repo() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_queue_consumers(repo_root)
    assert discovered, (
        "api/repository.py's claim_next_job uses FOR UPDATE SKIP LOCKED but "
        "discover_queue_consumers found none"
    )


def test_persistent_entities_finds_all_real_tables() -> None:
    """TASK-0004 group (b): migrations 0006/0007 added four more real
    tables (knowledge_sources, knowledge_source_versions, ingestion_jobs,
    knowledge_chunks) — this pin grows with them rather than staying at
    the six the name once literally counted (renamed off "...six_real_
    tables" since that number is no longer accurate).

    TASK-0011 (migration 0009, `docs/specs/phase2-contracts.md` §12.1):
    two more real tables, `knowledge_blobs` and `workspace_storage`."""
    repo_root = Path(__file__).resolve().parents[2]
    discovered = discover_persistent_entities(repo_root)
    identifiers = {d.identifier for d in discovered}
    assert identifiers == {
        "agents",
        "agent_config_versions",
        "audit_events",
        "users",
        "workspace_memberships",
        "workspaces",
        "knowledge_sources",
        "knowledge_source_versions",
        "knowledge_blobs",
        "workspace_storage",
        "ingestion_jobs",
        "knowledge_chunks",
        # TASK-0015, migration 0011 (contracts §15.1): the URL snapshot
        # model's three tables — identity, immutable content, membership.
        "knowledge_pages",
        "knowledge_page_versions",
        "knowledge_source_version_pages",
    }
