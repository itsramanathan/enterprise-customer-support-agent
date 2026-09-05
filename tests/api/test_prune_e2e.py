"""Harness batch unit [P-E2E] — `enterprise_support_agent.maintenance.prune_e2e`,
the mechanical cleanup of what one e2e run leaves under the SEEDED Demo
Agent.

Why this exists: e2e/tests/knowledge-files-steps.ts uploads under the seeded
agent (`e2e file upload <RUN_ID>`, `e2e storage summary <RUN_ID>`), which fix
11's per-run AGENT namespace (`e2e-<run>-*`, deleted by cascade) never owns,
and the product exposes no hard delete (contracts §1: DELETE = tombstone). So
every browser_qa gate left ~4 sources + finalized blob rows + objects on the
`blobs` volume + `workspace_storage.used_bytes` behind, forever (755 rows /
2.6 MB before the manual prune; 152 rows again at this unit's base sha).

The cleanup goes through the repository (one transaction: break the
`knowledge_source_versions.blob_id <-> knowledge_blobs.source_version_id`
FK cycle by nulling the blob side, DELETE the sources so the cascade takes
versions/jobs/chunks/pages, DELETE the blob rows, release the bytes) and
through the `BlobStore` port (never a hand-rolled volume layout) — so
accounting and objects stay consistent, exactly like the upload/finalize
path that created them.

Offline tests run against `FakeKnowledgeRepository`; the one `infra` test
proves the FK-cycle handling against the real compose Postgres, scoped to a
throwaway workspace (never the seeded one) and a uuid-derived run id.
"""
from __future__ import annotations

import asyncio
import importlib
import os
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import AsyncContextManager

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.repository import AgentRow, AsyncpgWorkspaceAgentRepository, KnowledgeSourceRow, MembershipRow
from enterprise_support_agent.domain.knowledge import BlobRow
from enterprise_support_agent.ports.blob_store import BlobStat, BlobWriter, temp_key_for

from ._knowledge_fake_repository import FakeKnowledgeRepository
from .conftest import infra_repository

REPO_ROOT = Path(__file__).resolve().parents[2]
GLOBAL_TEARDOWN = REPO_ROOT / "e2e" / "global-teardown.ts"

_NOW = datetime(2026, 9, 5, tzinfo=timezone.utc)
WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
OTHER_WS_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")

RUN_ID = "0badc0de"
OTHER_RUN_ID = "feedface"


def _prune_module() -> ModuleType:
    """RED-for-the-right-reason: a missing module is reported as a test
    FAILURE with the module's name, never as a collection-time
    ImportError that fails every test here for the wrong reason."""
    try:
        return importlib.import_module("enterprise_support_agent.maintenance.prune_e2e")
    except ImportError as exc:  # pragma: no cover - only reachable at RED
        pytest.fail(f"enterprise_support_agent.maintenance.prune_e2e is missing: {exc}")


class _RecordingBlobStore:
    """A `BlobStore` that only records deletes (the one port method the
    prune may use) — every other method raises, so a prune that tries to
    read or write an object is caught here, not hidden."""

    def __init__(self) -> None:
        self.deleted: list[str] = []

    def open_write(self, key: str) -> AsyncContextManager[BlobWriter]:
        raise AssertionError("prune must not write objects")

    def open_read(self, key: str) -> AsyncIterator[bytes]:
        raise AssertionError("prune must not read objects")

    async def rename(self, src: str, dst: str) -> None:
        raise AssertionError("prune must not rename objects")

    async def delete(self, key: str) -> None:
        self.deleted.append(key)

    async def stat(self, key: str) -> BlobStat | None:
        raise AssertionError("prune must not stat objects")


def _repo() -> FakeKnowledgeRepository:
    agents = [
        AgentRow(id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft", created_at=_NOW, updated_at=_NOW),
        AgentRow(
            id=OTHER_WS_AGENT_ID, workspace_id=OTHER_WORKSPACE_ID, name="Elsewhere", status="draft",
            created_at=_NOW, updated_at=_NOW,
        ),
    ]
    memberships = [MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=USER_ID, role="editor")]
    return FakeKnowledgeRepository(agents=agents, memberships=memberships)


async def _noop_rename() -> None:
    return None


async def _file_source(
    repo: FakeKnowledgeRepository, workspace_id: uuid.UUID, agent_id: uuid.UUID, *, title: str, expected: int, actual: int
) -> tuple[KnowledgeSourceRow, BlobRow]:
    """reserve -> written -> finalize, the same path the upload route takes.
    `actual != expected` on purpose: finalize re-meters `used_bytes` to the
    ACTUAL size, so a prune that released `expected_bytes` would leave the
    counter off by the difference — the tests below assert the exact
    number."""
    blob = await repo.reserve_blob(workspace_id, agent_id, expected_bytes=expected, content_type="text/plain", quota_bytes=1_000_000)
    await repo.mark_blob_written(blob.id, actual_bytes=actual, sha256="a" * 64)
    source = await repo.finalize_file_source(
        workspace_id, agent_id, blob_id=blob.id, title=title, file_name="doc.txt", mime_type="text/plain",
        actor_user_id=USER_ID, reason=None, request_id="r-prune", rename=_noop_rename,
    )
    finalized = await repo.get_blob(workspace_id, agent_id, blob.id)
    assert finalized is not None and finalized.state == "finalized"
    return source, finalized


async def _text_source(repo: FakeKnowledgeRepository, workspace_id: uuid.UUID, agent_id: uuid.UUID, *, title: str) -> KnowledgeSourceRow:
    return await repo.create_source(
        workspace_id, agent_id, source_type="text", title=title, content="hello " * 5, qa=None,
        actor_user_id=USER_ID, reason=None, request_id="r-prune-text",
    )


async def _used_bytes(repo: FakeKnowledgeRepository, workspace_id: uuid.UUID) -> int:
    summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[AGENT_ID, OTHER_WS_AGENT_ID])
    return summary.used_bytes


# ---------------------------------------------------------------------------
# prune_run against the fake repository
# ---------------------------------------------------------------------------


def test_prune_run_removes_the_runs_sources_blobs_objects_and_releases_their_bytes() -> None:
    prune_e2e = _prune_module()
    repo = _repo()
    store = _RecordingBlobStore()

    async def _run() -> None:
        upload, upload_blob = await _file_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e file upload {RUN_ID}", expected=100, actual=120)
        summary, summary_blob = await _file_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e storage summary {RUN_ID}", expected=50, actual=40)
        text = await _text_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e poisoned text source {RUN_ID}")
        # Unrelated rows, each one a way a suffix predicate could over-match:
        other_run, other_run_blob = await _file_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e file upload {OTHER_RUN_ID}", expected=10, actual=11)
        not_at_end = await _text_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e file upload {RUN_ID} (copy)")
        human = await _text_source(repo, WORKSPACE_ID, AGENT_ID, title="Refund policy")
        before = await _used_bytes(repo, WORKSPACE_ID)
        assert before == 120 + 40 + 11

        result = await prune_e2e.prune_run(repo, store, run_id=RUN_ID, workspace_id=WORKSPACE_ID)

        assert set(result.source_ids) == {upload.id, summary.id, text.id}
        assert sorted(result.blob_keys) == sorted([upload_blob.key, summary_blob.key])
        assert result.released_bytes_by_workspace == {WORKSPACE_ID: 120 + 40}
        assert await _used_bytes(repo, WORKSPACE_ID) == before - (120 + 40)

        for gone in (upload, summary, text):
            assert await repo.get_source(WORKSPACE_ID, AGENT_ID, gone.id) is None
            assert await repo.list_source_versions(WORKSPACE_ID, AGENT_ID, gone.id) == []
        assert await repo.get_blob(WORKSPACE_ID, AGENT_ID, upload_blob.id) is None
        assert await repo.get_blob(WORKSPACE_ID, AGENT_ID, summary_blob.id) is None

        for kept in (other_run, not_at_end, human):
            assert await repo.get_source(WORKSPACE_ID, AGENT_ID, kept.id) is not None
        kept_blob = await repo.get_blob(WORKSPACE_ID, AGENT_ID, other_run_blob.id)
        assert kept_blob is not None and kept_blob.state == "finalized"

        # Objects go through the port: the final key AND the temp key it was
        # staged under (delete of a missing key is idempotent by contract).
        assert sorted(store.deleted) == sorted(
            [upload_blob.key, temp_key_for(upload_blob.key), summary_blob.key, temp_key_for(summary_blob.key)]
        )
        assert other_run_blob.key not in store.deleted

    asyncio.run(_run())


def test_prune_run_scoped_to_a_workspace_never_touches_another_workspaces_run_rows() -> None:
    prune_e2e = _prune_module()
    repo = _repo()
    store = _RecordingBlobStore()

    async def _run() -> None:
        here, here_blob = await _file_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e file upload {RUN_ID}", expected=10, actual=10)
        elsewhere, elsewhere_blob = await _file_source(
            repo, OTHER_WORKSPACE_ID, OTHER_WS_AGENT_ID, title=f"e2e file upload {RUN_ID}", expected=20, actual=20
        )

        result = await prune_e2e.prune_run(repo, store, run_id=RUN_ID, workspace_id=WORKSPACE_ID)

        assert set(result.source_ids) == {here.id}
        assert await repo.get_source(OTHER_WORKSPACE_ID, OTHER_WS_AGENT_ID, elsewhere.id) is not None
        assert await repo.get_blob(OTHER_WORKSPACE_ID, OTHER_WS_AGENT_ID, elsewhere_blob.id) is not None
        assert await _used_bytes(repo, OTHER_WORKSPACE_ID) == 20
        assert store.deleted == [here_blob.key, temp_key_for(here_blob.key)]

        # `workspace_id=None` is the explicit every-workspace sweep.
        result_all = await prune_e2e.prune_run(repo, store, run_id=RUN_ID, workspace_id=None)
        assert set(result_all.source_ids) == {elsewhere.id}
        assert await _used_bytes(repo, OTHER_WORKSPACE_ID) == 0

    asyncio.run(_run())


def test_prune_run_is_a_no_op_when_no_title_carries_the_run_id() -> None:
    prune_e2e = _prune_module()
    repo = _repo()
    store = _RecordingBlobStore()

    async def _run() -> None:
        kept, kept_blob = await _file_source(repo, WORKSPACE_ID, AGENT_ID, title=f"e2e file upload {OTHER_RUN_ID}", expected=10, actual=12)
        before = await _used_bytes(repo, WORKSPACE_ID)

        result = await prune_e2e.prune_run(repo, store, run_id=RUN_ID, workspace_id=WORKSPACE_ID)

        assert result.source_ids == ()
        assert result.blob_keys == ()
        assert result.released_bytes_by_workspace == {}
        assert store.deleted == []
        assert await _used_bytes(repo, WORKSPACE_ID) == before
        assert await repo.get_source(WORKSPACE_ID, AGENT_ID, kept.id) is not None
        assert await repo.get_blob(WORKSPACE_ID, AGENT_ID, kept_blob.id) is not None

    asyncio.run(_run())


@pytest.mark.parametrize("run_id", ["", "   ", "\t"])
def test_prune_run_refuses_a_blank_run_id_before_touching_anything(run_id: str) -> None:
    """A blank suffix matches EVERY title — the one input that would turn
    this tool into `DELETE FROM knowledge_sources`. Refused up front."""
    prune_e2e = _prune_module()
    repo = _repo()
    store = _RecordingBlobStore()

    async def _run() -> None:
        kept = await _text_source(repo, WORKSPACE_ID, AGENT_ID, title="Refund policy")
        with pytest.raises(ValueError, match="run id"):
            await prune_e2e.prune_run(repo, store, run_id=run_id, workspace_id=WORKSPACE_ID)
        assert await repo.get_source(WORKSPACE_ID, AGENT_ID, kept.id) is not None
        assert store.deleted == []

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# the CLI: refusals that never open a connection
# ---------------------------------------------------------------------------


def test_main_refuses_a_blank_run_id_with_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    prune_e2e = _prune_module()
    assert prune_e2e.main(["--run-id", "   "]) == 2
    assert "run id" in capsys.readouterr().err


def test_main_refuses_outside_development_or_test(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Same posture as `api/seed.py` and the `inject_failure` seam: a hard
    delete keyed on a title suffix is dev/test tooling; a production
    process must refuse before it opens a connection."""
    prune_e2e = _prune_module()
    for environment in (Environment.staging, Environment.production):
        # `model_copy` past validation: Settings itself refuses several
        # dev defaults outside development|test (inline job execution, the
        # `none` scanner, ...), so a directly-constructed staging Settings
        # would fail for ITS reasons, not the prune's. The refusal under
        # test here must be the prune's own.
        settings = Settings(session_secret="a" * 32).model_copy(update={"environment": environment})
        monkeypatch.setattr(prune_e2e, "Settings", lambda _s=settings: _s)
        assert prune_e2e.main(["--run-id", RUN_ID]) == 2
        assert environment.value in capsys.readouterr().err


def test_ensure_prunable_environment_admits_development_and_test() -> None:
    prune_e2e = _prune_module()
    for environment in (Environment.development, Environment.test):
        prune_e2e.ensure_prunable_environment(Settings(session_secret="a" * 32, environment=environment))


# ---------------------------------------------------------------------------
# the e2e teardown invokes the module, guarded by E2E_RUN_ID
# ---------------------------------------------------------------------------


def test_global_teardown_invokes_prune_e2e_in_the_app_container_only_when_a_run_id_is_set() -> None:
    """structural: paired with the `test_prune_run_*` tests above, which
    prove the module the teardown invokes actually removes the run's rows,
    objects and bytes. This pin only guards the WIRING — that
    e2e/global-teardown.ts still reaches the module (inside the `app`
    container, the only place the `blobs` volume is mounted), and only
    when `E2E_RUN_ID` names a run (a bare `npx playwright test` gives each
    worker its own random id, so there is no single run to prune)."""
    source = GLOBAL_TEARDOWN.read_text(encoding="utf-8")
    assert "enterprise_support_agent.maintenance.prune_e2e" in source, (
        "global-teardown.ts no longer invokes the prune module — the seeded-agent leak this unit closed is open again"
    )
    assert "process.env.E2E_RUN_ID" in source, "the prune must be a no-op when E2E_RUN_ID is unset"
    assert '"--run-id"' in source, "the prune must be scoped to this run's id"
    assert '"exec"' in source and '"app"' in source, (
        "the prune must run inside the compose `app` container — the blobs volume is not reachable from the host"
    )


# ---------------------------------------------------------------------------
# infra: the FK cycle is handled by the repository path, not DDL
# ---------------------------------------------------------------------------


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute("INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name)
    return agent_id


def _write_object(root: Path, key: str, payload: bytes) -> Path:
    full = root / key
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(payload)
    return full


@pytest.mark.infra
def test_prune_run_handles_the_version_blob_fk_cycle_through_the_repository_path(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path: Path
) -> None:
    """Real Postgres: `knowledge_source_versions.blob_id -> knowledge_blobs`
    and `knowledge_blobs.source_version_id -> knowledge_source_versions`
    are both NO ACTION, and the version rows are guarded by an UPDATE
    trigger. The manual prune needed transactional DDL; the repository
    path must not. Scoped to the throwaway infra workspace and a
    uuid-derived run id so a defect here can never reach the seeded rows."""
    prune_e2e = _prune_module()
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    run_id = uuid.uuid4().hex[:8]
    other_run_id = uuid.uuid4().hex[:8]
    store = LocalBlobStore(str(tmp_path))

    async def _finalize(
        repo: AsyncpgWorkspaceAgentRepository, agent_id: uuid.UUID, *, title: str, actual: int
    ) -> tuple[uuid.UUID, str]:
        blob = await repo.reserve_blob(workspace_id, agent_id, expected_bytes=8, content_type="text/plain", quota_bytes=1_000_000)
        await repo.mark_blob_written(blob.id, actual_bytes=actual, sha256="b" * 64)
        _write_object(tmp_path, blob.key, b"x" * actual)
        source = await repo.finalize_file_source(
            workspace_id, agent_id, blob_id=blob.id, title=title, file_name="doc.txt", mime_type="text/plain",
            actor_user_id=user_id, reason=None, request_id="r-prune-infra", rename=_noop_rename,
        )
        return source.id, blob.key

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "prune-e2e-probe")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            probe_id, probe_key = await _finalize(repo, agent_id, title=f"e2e prune probe {run_id}", actual=16)
            keep_id, keep_key = await _finalize(repo, agent_id, title=f"e2e prune keep {other_run_id}", actual=32)

            result = await prune_e2e.prune_run(repo, store, run_id=run_id, workspace_id=workspace_id)
            assert result.source_ids == (probe_id,)
            assert result.blob_keys == (probe_key,)
            assert result.released_bytes_by_workspace == {workspace_id: 16}

        check = await asyncpg.connect(infra_settings.database_url)
        try:
            assert await check.fetchval("SELECT count(*) FROM knowledge_sources WHERE id = $1", probe_id) == 0
            assert await check.fetchval("SELECT count(*) FROM knowledge_source_versions WHERE source_id = $1", probe_id) == 0
            assert await check.fetchval("SELECT count(*) FROM knowledge_blobs WHERE key = $1", probe_key) == 0
            assert await check.fetchval("SELECT count(*) FROM knowledge_sources WHERE id = $1", keep_id) == 1
            assert await check.fetchval("SELECT count(*) FROM knowledge_blobs WHERE key = $1 AND state = 'finalized'", keep_key) == 1
            assert await check.fetchval("SELECT used_bytes FROM workspace_storage WHERE workspace_id = $1", workspace_id) == 32
        finally:
            await check.close()

        assert not (tmp_path / probe_key).exists(), "the pruned object must be gone from the store"
        assert (tmp_path / keep_key).exists(), "the other run's object must be untouched"

    asyncio.run(_run())


def test_the_infra_test_never_targets_the_seeded_workspace() -> None:
    """The infra test above deletes rows on the SHARED compose Postgres;
    this pins that it is scoped to `infra_workspace` (a throwaway) and
    never passes `workspace_id=None` — a defect in the prune could
    otherwise reach the seeded Demo Agent's real rows."""
    source = Path(__file__).read_text(encoding="utf-8")
    infra_body = source.split("def test_prune_run_handles_the_version_blob_fk_cycle_through_the_repository_path", 1)[1]
    infra_body = infra_body.split("def test_the_infra_test_never_targets_the_seeded_workspace", 1)[0]
    assert "workspace_id=workspace_id" in infra_body
    assert "workspace_id=None" not in infra_body
    assert "00000000-0000-0000-0000-000000000001" not in infra_body


def test_module_path_matches_the_documented_cli() -> None:
    """`python3 -m enterprise_support_agent.maintenance.prune_e2e --run-id X`
    is what e2e/global-teardown.ts runs; the module must be importable
    under exactly that dotted path and expose `main`."""
    prune_e2e = _prune_module()
    assert callable(prune_e2e.main)
    assert os.path.basename(prune_e2e.__file__ or "") == "prune_e2e.py"

