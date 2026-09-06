"""Live-Postgres proof of §1's "Sanitize before persist" — seeded PII
never reaches disk, and `content_sha256` is computed over sanitized text
(TASK-0004 c1-6). A fake repository has no persisted rows to inspect;
this reads back the ACTUAL `knowledge_source_versions.content` and
`knowledge_chunks.text` bytes Postgres holds.

Also covers tenancy isolation for retrieval (§4): a cross-workspace
identical corpus must never leak across the workspace boundary the
retrieval query is scoped to.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge.chunking_fixed_window import (
    FixedWindowChunkingStrategy,
)
from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
    DeterministicEmbeddingProvider,
)
from enterprise_support_agent.adapters.knowledge.ingestion_runner import InlineIngestionRunner
from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.domain.knowledge import ChunkingOptions

from .conftest import infra_repository

pytestmark = pytest.mark.infra

_CHUNK_OPTIONS = ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100)

_SEEDED_PII_TEXT = (
    "Contact Jane Doe at jane.doe@example.com or 415-555-2671. "
    "Card 4111 1111 1111 1111 on file, SSN 512-33-9871 for verification."
)


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


def test_seeded_pii_absent_from_persisted_version_and_chunk_rows_and_hash_input(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "pii-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id,
                agent_id,
                source_type="text",
                title="PII doc",
                content=_SEEDED_PII_TEXT,
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue="default"
            )
            runner = InlineIngestionRunner(
                repository=repo,  # type: ignore[arg-type]
                embedding_provider=DeterministicEmbeddingProvider(dimensions=64),
                chunker=FixedWindowChunkingStrategy(trace_id="t", session_id="s"),
                chunk_options=_CHUNK_OPTIONS,
                workspace_id=workspace_id,
                agent_id=agent_id,
                actor_user_id=user_id,
                request_id="r-run",
                lease_seconds=60, queue="default",
            )
            final_job = await runner.run(job.id)
            assert final_job.status == "succeeded", final_job.error

        # Read back the RAW bytes Postgres actually holds — never through
        # the repository, which would just hand back what it itself wrote.
        raw = await asyncpg.connect(infra_settings.database_url)
        try:
            version_rows = await raw.fetch(
                "SELECT content, content_sha256 FROM knowledge_source_versions WHERE source_id = $1", source.id
            )
            assert version_rows, "expected at least one persisted version"
            for row in version_rows:
                assert "jane.doe@example.com" not in row["content"]
                assert "415-555-2671" not in row["content"]
                assert "4111 1111 1111 1111" not in row["content"]
                assert "512-33-9871" not in row["content"]
                # content_sha256 is computed over SANITIZED text (§1) — it
                # can never match a hash of the raw seeded PII string.
                assert row["content_sha256"] != hashlib.sha256(_SEEDED_PII_TEXT.encode("utf-8")).hexdigest()
                assert row["content_sha256"] == hashlib.sha256(sanitize(_SEEDED_PII_TEXT).encode("utf-8")).hexdigest()

            chunk_rows = await raw.fetch("SELECT text FROM knowledge_chunks WHERE source_id = $1", source.id)
            assert chunk_rows, "expected at least one persisted chunk"
            for row in chunk_rows:
                assert "jane.doe@example.com" not in row["text"]
                assert "415-555-2671" not in row["text"]
                assert "4111 1111 1111 1111" not in row["text"]
                assert "512-33-9871" not in row["text"]

            audit_rows = await raw.fetch(
                "SELECT before, after FROM audit_events WHERE resource_id = $1", source.id
            )
            for row in audit_rows:
                for blob in (row["before"], row["after"]):
                    if blob:
                        assert "jane.doe@example.com" not in blob
                        assert "415-555-2671" not in blob
        finally:
            await raw.close()

    asyncio.run(_run())


def test_cross_workspace_identical_corpus_is_isolated_at_retrieval(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_a = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    workspace_b = uuid.uuid4()

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            await setup.execute(
                "INSERT INTO workspaces (id, name) VALUES ($1, $2)", workspace_b, f"infra-test-b-{workspace_b}"
            )
            agent_a = await _insert_agent(setup, workspace_a, "cross-ws-a")
            agent_b = await _insert_agent(setup, workspace_b, "cross-ws-b")
        finally:
            await setup.close()

        try:
            async with infra_repository(infra_settings) as repo:
                identical_content = "The onboarding checklist covers device setup and access."
                source_a = await repo.create_source(
                    workspace_a, agent_a, source_type="text", title="Doc", content=identical_content, qa=None,
                    actor_user_id=user_id, reason=None, request_id="r-a-create",
                )
                job_a = await repo.create_ingestion_job(
                    workspace_a, agent_a, source_a.id, request_id="r-a-job", actor_user_id=user_id, max_attempts=3, queue="default"
                )
                runner_a = InlineIngestionRunner(
                    repository=repo,  # type: ignore[arg-type]
                    embedding_provider=DeterministicEmbeddingProvider(dimensions=64),
                    chunker=FixedWindowChunkingStrategy(trace_id="t", session_id="s"),
                    chunk_options=_CHUNK_OPTIONS,
                    workspace_id=workspace_a,
                    agent_id=agent_a,
                    actor_user_id=user_id,
                    request_id="r-a-run",
                    lease_seconds=60, queue="default",
                )
                final_a = await runner_a.run(job_a.id)
                assert final_a.status == "succeeded"

                embedding = (await DeterministicEmbeddingProvider(dimensions=64).embed([identical_content]))[0]

                hits_a = await repo.retrieve(workspace_a, agent_a, embedding, limit=10)
                assert hits_a, "workspace A must see its own corpus"

                hits_b = await repo.retrieve(workspace_b, agent_b, embedding, limit=10)
                assert hits_b == [], "workspace B must see NOTHING despite an identical corpus/query"
        finally:
            cleanup = await asyncpg.connect(infra_settings.database_url)
            try:
                await cleanup.execute("DELETE FROM workspaces WHERE id = $1", workspace_b)
            finally:
                await cleanup.close()

    asyncio.run(_run())
