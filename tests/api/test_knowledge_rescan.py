"""TASK-0012 group (d) — HTTP-surface proofs for `docs/specs/
phase2-contracts.md` §13.5's rescan route (`POST …/versions/{vid}/rescan`)
plus the worker's own rescan-kind execution (infra).

Offline (role/auth/409/404/audit) with `_knowledge_fake_repository.
FakeKnowledgeRepository` and a real `LocalBlobStore` rooted under
`tmp_path` — same split `test_knowledge_upload_download.py`'s own
docstring documents. The worker-execution proof
(`test_worker_rescan_rewrites_only_scan_columns_and_a_flagged_active_version_stays_active`)
is `@pytest.mark.infra`, against real Postgres, per the team-lead brief's
own split between fake-repository logic tests and real-Postgres proofs.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import uuid
from datetime import datetime, timezone

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow
from enterprise_support_agent.api.routes.knowledge import get_blob_store
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

_NOW = datetime(2026, 8, 29, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")

EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e2")
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e3")
ADMIN_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e4")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"

SETTINGS = Settings(session_secret="a" * 32)


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=VIEWER_USER_ID, role="viewer"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=ADMIN_USER_ID, role="admin"),
    ]


def _app_and_repo(tmp_path, settings: Settings = SETTINGS) -> tuple[FastAPI, FakeKnowledgeRepository, LocalBlobStore]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT], memberships=_memberships())
    blob_store = LocalBlobStore(str(tmp_path))
    app = create_app(settings, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    app.dependency_overrides[get_blob_store] = lambda: blob_store
    return app, repository, blob_store


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _admin(app: FastAPI) -> TestClient:
    return _client_for(app, ADMIN_USER_ID)


def _editor(app: FastAPI) -> TestClient:
    return _client_for(app, EDITOR_USER_ID)


def _viewer(app: FastAPI) -> TestClient:
    return _client_for(app, VIEWER_USER_ID)


def _non_member(app: FastAPI) -> TestClient:
    return _client_for(app, NON_MEMBER_USER_ID)


def _multipart_body(boundary: str, *, title: str = "Doc", file_content: bytes = b"hello world") -> bytes:
    return (
        f'--{boundary}\r\nContent-Disposition: form-data; name="title"\r\n\r\n{title}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="report.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
    ).encode() + file_content + f"\r\n--{boundary}--\r\n".encode()


def _upload_and_get_ids(client: TestClient, *, file_content: bytes = b"hello world") -> tuple[str, str]:
    boundary = "rsb1"
    body = _multipart_body(boundary, file_content=file_content)
    resp = client.post(
        f"{_BASE}/sources/upload",
        content=body,
        headers={"content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert resp.status_code == 201, resp.text
    source = resp.json()["source"]
    return source["id"], source["latest_version"]["id"]


def _create_text_source(client: TestClient) -> str:
    resp = client.post(f"{_BASE}/sources", json={"source_type": "text", "title": "Doc", "content": "hello " * 5})
    assert resp.status_code == 201, resp.text
    return resp.json()["source"]["id"]


# ---------------------------------------------------------------------------
# Route: roles, audit, 409, 404.
# ---------------------------------------------------------------------------


def test_admin_202_editor_403_non_member_404_no_cookie_401_and_rescan_requested_audited(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    source_id, version_id = _upload_and_get_ids(_editor(app))

    audit_count_before = len(repo.audit_events)
    url = f"{_BASE}/sources/{source_id}/versions/{version_id}/rescan"

    admin_resp = _admin(app).post(url)
    assert admin_resp.status_code == 202, admin_resp.text
    assert admin_resp.json()["job"]["status"] == "queued"

    events = [e for e in repo.audit_events if e["action"] == "knowledge_source.rescan_requested"]
    assert len(repo.audit_events) == audit_count_before + 1
    assert len(events) == 1
    details = events[0]["details"]
    assert isinstance(details, dict)
    assert details["version_id"] == version_id

    editor_resp = _editor(app).post(url)
    assert editor_resp.status_code == 403, editor_resp.text

    non_member_resp = _non_member(app).post(url)
    assert non_member_resp.status_code == 404

    no_cookie_resp = TestClient(app).post(url)
    assert no_cookie_resp.status_code == 401


def test_rescan_is_409_while_any_job_is_open_and_train_is_409_while_a_rescan_is_open(tmp_path) -> None:
    worker_settings = Settings(session_secret="a" * 32, knowledge_job_execution="worker")
    app, repo, blob_store = _app_and_repo(tmp_path, settings=worker_settings)
    admin = _admin(app)
    source_id, version_id = _upload_and_get_ids(_editor(app))
    url = f"{_BASE}/sources/{source_id}/versions/{version_id}/rescan"
    train_url = f"{_BASE}/sources/{source_id}/train"

    # A queued TRAIN job open -> rescan is 409, no new row.
    train_resp = admin.post(train_url)
    assert train_resp.status_code == 202, train_resp.text
    jobs_before = len(repo._sources[uuid.UUID(source_id)].jobs)

    rescan_conflict = admin.post(url)
    assert rescan_conflict.status_code == 409, rescan_conflict.text
    assert len(repo._sources[uuid.UUID(source_id)].jobs) == jobs_before

    # Clear the train job, then rescan succeeds.
    train_job_id = uuid.UUID(train_resp.json()["job"]["id"])
    state = repo._sources[uuid.UUID(source_id)]
    state.jobs = [
        dataclasses.replace(j, status="succeeded") if j.id == train_job_id else j for j in state.jobs
    ]

    rescan_resp = admin.post(url)
    assert rescan_resp.status_code == 202, rescan_resp.text

    # Symmetric: while the rescan row is open, train is 409 too.
    train_conflict = admin.post(train_url)
    assert train_conflict.status_code == 409, train_conflict.text
    assert train_conflict.json()["code"] == "conflict"


def test_rescan_on_a_version_outside_scope_or_a_text_version_is_404(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    admin = _admin(app)

    # Outside scope entirely: a made-up version id.
    bogus_url = f"{_BASE}/sources/{uuid.uuid4()}/versions/{uuid.uuid4()}/rescan"
    assert admin.post(bogus_url).status_code == 404

    # A text-typed version (no blob_id) is 404 too.
    text_source_id = _create_text_source(_editor(app))
    resp = repo._sources[uuid.UUID(text_source_id)]
    text_version_id = resp.versions[0].id
    text_url = f"{_BASE}/sources/{text_source_id}/versions/{text_version_id}/rescan"
    assert admin.post(text_url).status_code == 404


# ---------------------------------------------------------------------------
# Worker: rescan rewrites scan columns only; a flagged ACTIVE version
# stays active (infra, real Postgres).
# ---------------------------------------------------------------------------


class _FakeEmbeddingProvider:
    dimensions = 64

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * self.dimensions for _ in texts]


class _FlaggingMalwareScanner:
    async def scan(self, data: bytes):
        from enterprise_support_agent.ports.malware_scanner import ScanResult, ScanStatus

        return ScanResult(status=ScanStatus.FLAGGED, engine="test-flagging", signature_version="2")


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
        agent_id, workspace_id, f"rescan-infra-{agent_id}",
    )
    return agent_id


async def _insert_finalized_file_version(
    connection: asyncpg.Connection,
    blob_store: LocalBlobStore,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
    content: bytes,
) -> tuple[uuid.UUID, uuid.UUID]:
    source_id = uuid.uuid4()
    version_id = uuid.uuid4()
    blob_id = uuid.uuid4()
    key = f"{blob_id.hex[:2]}/{blob_id}"
    async with blob_store.open_write(key) as writer:
        await writer.write(content)
    sha256 = hashlib.sha256(content).hexdigest()
    parsed_sha = hashlib.sha256(b"already-parsed-content").hexdigest()
    await connection.execute(
        "INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title) "
        "VALUES ($1, $2, $3, 'file', 'rescan infra source')",
        source_id, workspace_id, agent_id,
    )
    await connection.execute(
        "INSERT INTO knowledge_blobs "
        "(id, workspace_id, agent_id, source_version_id, key, expected_bytes, actual_bytes, sha256, "
        " content_type, state, finalized_at) "
        "VALUES ($1, $2, $3, NULL, $4, $5, $5, $6, 'text/plain', 'finalized', now())",
        blob_id, workspace_id, agent_id, key, len(content), sha256,
    )
    # ALREADY parsed and ACTIVE — a rescan must never touch content/status.
    await connection.execute(
        "INSERT INTO knowledge_source_versions "
        "(id, source_id, version, content_sha256, content, status, created_by, "
        " file_name, mime_type, byte_size, blob_id, blob_sha256, scan_status, scan_engine) "
        "VALUES ($1, $2, 1, $3, 'already-parsed-content', 'active', $4, 'report.txt', 'text/plain', "
        "$5, $6, $7, 'clean', 'none')",
        version_id, source_id, parsed_sha, user_id, len(content), blob_id, sha256,
    )
    await connection.execute(
        "UPDATE knowledge_blobs SET source_version_id = $1 WHERE id = $2", version_id, blob_id
    )
    await connection.execute(
        "UPDATE knowledge_sources SET active_version_id = $1 WHERE id = $2", version_id, source_id
    )
    return source_id, version_id


@pytest.mark.infra
def test_worker_rescan_rewrites_only_scan_columns_and_a_flagged_active_version_stays_active(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings, tmp_path
) -> None:
    from .conftest import infra_repository
    from enterprise_support_agent.knowledge.ingestion_worker import WorkerDeps, run_once

    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        blob_store = LocalBlobStore(str(tmp_path))
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id)
            source_id, version_id = await _insert_finalized_file_version(
                setup, blob_store, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                content=b"bytes the rescan will flag",
            )
        finally:
            await setup.close()

        queue = f"q-rescan-{uuid.uuid4().hex[:10]}"
        settings = Settings(session_secret="a" * 32, knowledge_job_queue=queue)
        async with infra_repository(infra_settings) as repo:
            job = await repo.enqueue_rescan_job(
                workspace_id, agent_id, source_id, version_id,
                request_id="r-rescan-infra", actor_user_id=user_id, max_attempts=3, queue=queue,
            )
            deps = WorkerDeps(
                repository=repo, embedding_provider=_FakeEmbeddingProvider(), settings=settings,
                blob_store=blob_store, malware_scanner=_FlaggingMalwareScanner(),
            )
            claimed = await run_once(deps, lease_owner="worker-rescan-1")
            assert claimed is True

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "succeeded", after_job.error

            version = await repo.get_source_version(workspace_id, agent_id, source_id, version_id)
            assert version is not None
            # ONLY the scan columns changed.
            assert version.scan_status == "flagged"
            assert version.scan_engine == "test-flagging"
            assert version.scan_signature_version == "2"
            assert version.content == "already-parsed-content"  # untouched
            assert version.status == "active"  # untouched -- stays active

            source = await repo.get_source(workspace_id, agent_id, source_id)
            assert source is not None
            assert source.active_version_id == version_id  # no automatic deactivation

    asyncio.run(_run())
