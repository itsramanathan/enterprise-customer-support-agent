"""TASK-0011 (c) — `docs/specs/phase2-contracts.md` §12.7 storage
summary routes: agent scope (`GET .../knowledge/storage`, viewer+) and
workspace scope (`GET /api/v1/workspaces/{ws}/storage`, admin+)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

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

_NOW = datetime(2026, 8, 28, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
OTHER_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")

EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e2")
ADMIN_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e4")
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e3")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)
OTHER_AGENT = AgentRow(
    id=OTHER_AGENT_ID, workspace_id=WORKSPACE_ID, name="Other Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"
_WORKSPACE_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}"

SETTINGS = Settings(
    session_secret="a" * 32,
    knowledge_upload_max_bytes=1000,
    knowledge_storage_quota_bytes=1000,
    knowledge_filename_max_chars=50,
)


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=VIEWER_USER_ID, role="viewer"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=ADMIN_USER_ID, role="admin"),
    ]


def _app_and_repo(tmp_path) -> tuple[FastAPI, FakeKnowledgeRepository, LocalBlobStore]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT, OTHER_AGENT], memberships=_memberships())
    blob_store = LocalBlobStore(str(tmp_path))
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    app.dependency_overrides[get_blob_store] = lambda: blob_store
    return app, repository, blob_store


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _multipart_body(boundary: str, *, filename: str, file_content: bytes, title: str = "Doc") -> bytes:
    return (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\n{title}\r\n"
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
    ).encode() + file_content + f"\r\n--{boundary}--\r\n".encode()


def _upload(client: TestClient, base: str, *, filename: str, file_content: bytes) -> dict:
    boundary = "sb1"
    body = _multipart_body(boundary, filename=filename, file_content=file_content)
    resp = client.post(
        f"{base}/sources/upload",
        content=body,
        headers={"content-type": f"multipart/form-data; boundary={boundary}", "content-length": str(len(body))},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["source"]


def test_agent_scope_viewer_and_editor_200_finalized_only_workspace_scope_admin_200_by_agent_limited_non_member_404(
    tmp_path,
) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    editor = _client_for(app, EDITOR_USER_ID)
    _upload(editor, _BASE, filename="a.txt", file_content=b"12345")
    _upload(editor, _BASE, filename="b.txt", file_content=b"1234567890")

    viewer_resp = _client_for(app, VIEWER_USER_ID).get(f"{_BASE}/storage")
    assert viewer_resp.status_code == 200, viewer_resp.text
    assert viewer_resp.json() == {"finalized_bytes": 15, "version_count": 2}

    editor_resp = editor.get(f"{_BASE}/storage")
    assert editor_resp.status_code == 200
    assert editor_resp.json()["finalized_bytes"] == 15

    non_member_resp = _client_for(app, NON_MEMBER_USER_ID).get(f"{_BASE}/storage")
    assert non_member_resp.status_code == 404

    admin_resp = _client_for(app, ADMIN_USER_ID).get(f"{_WORKSPACE_BASE}/storage")
    assert admin_resp.status_code == 200, admin_resp.text
    payload = admin_resp.json()
    assert payload["finalized_bytes"] == 15
    assert payload["quota_bytes"] == SETTINGS.knowledge_storage_quota_bytes
    by_agent = {entry["agent_id"]: entry for entry in payload["by_agent"]}
    assert str(AGENT_ID) in by_agent
    assert by_agent[str(AGENT_ID)]["finalized_bytes"] == 15
    # The other agent (no uploads) never appears -- agent_storage_summary/
    # workspace_storage_summary only include agents with finalized rows.
    assert str(OTHER_AGENT_ID) not in by_agent

    editor_workspace_resp = editor.get(f"{_WORKSPACE_BASE}/storage")
    assert editor_workspace_resp.status_code == 403

    non_member_workspace_resp = _client_for(app, NON_MEMBER_USER_ID).get(f"{_WORKSPACE_BASE}/storage")
    assert non_member_workspace_resp.status_code == 404


def test_storage_routes_are_read_only_and_membership_scoped(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    admin = _client_for(app, ADMIN_USER_ID)

    audit_count_before = len(repo.audit_events)
    resp1 = admin.get(f"{_WORKSPACE_BASE}/storage")
    assert resp1.status_code == 200
    resp2 = _client_for(app, VIEWER_USER_ID).get(f"{_BASE}/storage")
    assert resp2.status_code == 200
    assert len(repo.audit_events) == audit_count_before

    no_cookie_resp = TestClient(app).get(f"{_WORKSPACE_BASE}/storage")
    assert no_cookie_resp.status_code == 401
    no_cookie_resp_agent = TestClient(app).get(f"{_BASE}/storage")
    assert no_cookie_resp_agent.status_code == 401
