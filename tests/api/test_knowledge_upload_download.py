"""TASK-0011 (c) — HTTP-surface proofs for `docs/specs/phase2-contracts.md`
§12.3 (upload) and part of §12.5 (download; blocked, see note below).

Offline, with `_knowledge_fake_repository.FakeKnowledgeRepository` for
tenancy/DB state and a REAL `LocalBlobStore` (`adapters/knowledge/
blob_store_local.py`) rooted under `tmp_path` for the object store — the
route under test streams real bytes through a real filesystem writer,
only the Postgres side is faked (same split
`test_knowledge_sources.py`'s own docstring documents for the rest of
this module).

Download-route tests are NOT in this file yet: `WorkspaceAgentRepository`
has no §12.5 download-audit method (`FOR SHARE` read + `knowledge_source.
download` audit, one transaction) as of this commit — a repository-layer
gap outside this task's group-(c) scope fence, reported to the team lead.
The download route itself is not implemented pending that method landing;
`test_knowledge_storage.py` and this file's upload/train-conflict tests
are unblocked and cover everything else in TASK-0011 group (c)'s risk
surface that does not require it.
"""
from __future__ import annotations

import ast
import uuid
from datetime import datetime, timezone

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

_NOW = datetime(2026, 8, 28, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
OTHER_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")

EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e2")
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e3")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"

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
    ]


def _app_and_repo(tmp_path, settings: Settings = SETTINGS) -> tuple[FastAPI, FakeKnowledgeRepository, LocalBlobStore]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT], memberships=_memberships())
    blob_store = LocalBlobStore(str(tmp_path))
    app = create_app(settings)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    app.dependency_overrides[get_blob_store] = lambda: blob_store
    return app, repository, blob_store


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _editor(app: FastAPI) -> TestClient:
    return _client_for(app, EDITOR_USER_ID)


def _viewer(app: FastAPI) -> TestClient:
    return _client_for(app, VIEWER_USER_ID)


def _non_member(app: FastAPI) -> TestClient:
    return _client_for(app, NON_MEMBER_USER_ID)


def _multipart_body(
    boundary: str,
    *,
    fields: dict[str, str] | None = None,
    file_field: str = "file",
    filename: str = "report.txt",
    file_content: bytes = b"hello world",
    content_type: str = "text/plain",
) -> bytes:
    parts: list[bytes] = []
    for name, value in (fields or {}).items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
        + file_content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts)


def _post_upload(
    client: TestClient,
    url: str,
    *,
    body: bytes,
    boundary: str = "testboundary",
    content_length: int | None | str = "auto",
    method: str = "POST",
):
    headers = {"content-type": f"multipart/form-data; boundary={boundary}"}
    if content_length == "auto":
        req = client.build_request(method, url, content=body, headers=headers)
    elif content_length is None:
        # A generator forces httpx to NOT compute a Content-Length header
        # at all -- the only way to exercise "the header is absent".
        def _gen():
            yield body

        req = client.build_request(method, url, content=_gen(), headers=headers)
    else:
        headers["content-length"] = str(content_length)
        req = client.build_request(method, url, content=body, headers=headers)
    return client.send(req)


# --- upload: roles, 201/200 -------------------------------------------


def test_editor_uploads_201_and_new_version_200_viewer_403_non_member_404_no_cookie_401(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)

    body = _multipart_body("b1", fields={"title": "My Doc"}, filename="report.txt", file_content=b"hello world")
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1")
    assert resp.status_code == 201, resp.text
    source = resp.json()["source"]
    assert source["source_type"] == "file"
    assert source["file"]["name"] == "report.txt"
    assert source["file"]["byte_size"] == len(b"hello world")
    assert source["file"]["blob_state"] == "finalized"

    source_id = source["id"]
    body2 = _multipart_body("b2", filename="v2.txt", file_content=b"second version bytes")
    resp2 = _post_upload(
        _editor(app), f"{_BASE}/sources/{source_id}/upload", body=body2, boundary="b2", method="PUT"
    )
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["source"]["file"]["name"] == "v2.txt"

    viewer_body = _multipart_body("b3", fields={"title": "Nope"})
    viewer_resp = _post_upload(_viewer(app), f"{_BASE}/sources/upload", body=viewer_body, boundary="b3")
    assert viewer_resp.status_code == 403

    non_member_body = _multipart_body("b4", fields={"title": "Nope"})
    non_member_resp = _post_upload(_non_member(app), f"{_BASE}/sources/upload", body=non_member_body, boundary="b4")
    assert non_member_resp.status_code == 404

    no_cookie_client = TestClient(app)
    no_cookie_resp = _post_upload(
        no_cookie_client, f"{_BASE}/sources/upload", body=_multipart_body("b5", fields={"title": "x"}), boundary="b5"
    )
    assert no_cookie_resp.status_code == 401


def test_content_length_over_max_is_refused_413_before_the_body_is_read(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    body = _multipart_body("b1", fields={"title": "Doc"}, file_content=b"x" * 10)
    resp = _post_upload(
        _editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1",
        content_length=SETTINGS.knowledge_upload_max_bytes + 1,
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "upload_too_large"
    # No blob row was ever reserved -- the refusal happened before any
    # body byte was read, per §12.3 step 1.
    assert repo._blobs == {}
    assert repo._workspace_storage == {}


def test_missing_content_length_is_411(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    body = _multipart_body("b1", fields={"title": "Doc"})
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1", content_length=None)
    assert resp.status_code == 411, resp.text
    assert resp.json()["code"] == "length_required"
    assert repo._blobs == {}


def test_a_part_that_overruns_the_declared_bytes_is_refused_413_mid_stream_with_temp_deleted_and_reservation_released(
    tmp_path,
) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    # Declare a tiny Content-Length while the actual file part is much
    # larger -- the mid-stream check fires once written bytes exceed the
    # declared value.
    big_content = b"y" * 500
    body = _multipart_body("b1", fields={"title": "Doc"}, file_content=big_content)
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1", content_length=20)
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "upload_too_large"

    # Exactly one blob row exists (the reservation), and it ended up
    # `deleted`, never `finalized` -- the reservation was released.
    assert len(repo._blobs) == 1
    (blob,) = repo._blobs.values()
    assert blob.state == "deleted"
    # used_bytes returned to zero -- the release credited the reservation back.
    assert repo._workspace_storage[WORKSPACE_ID]["used_bytes"] == 0
    # The temp object was deleted by the writer's own abort-on-exception
    # cleanup (ports/blob_store.py's contract) -- nothing lingers on disk
    # under this store's root for this blob's key.
    import asyncio

    from enterprise_support_agent.ports.blob_store import temp_key_for

    async def _stat() -> object:
        return await blob_store.stat(temp_key_for(blob.key))

    stat = asyncio.run(_stat())
    assert stat is None
    # No source/version was ever created.
    assert repo._sources == {}


def test_upload_refused_audit_carries_only_reason_kind_byte_size_and_mime_declared(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    body = _multipart_body(
        "b1", fields={"title": "Doc"}, filename="bob@example.com secret.txt", file_content=b"z" * 500
    )
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1", content_length=20)
    assert resp.status_code == 413

    refusal_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.upload_refused"]
    assert len(refusal_events) == 1
    details = refusal_events[0]["details"]
    assert isinstance(details, dict)
    assert set(details.keys()) == {"reason_kind", "byte_size", "mime_declared"}
    assert details["reason_kind"] == "upload_too_large"
    assert details["mime_declared"] == "text/plain"
    # No filename, no content, anywhere in the details.
    assert "bob@example.com" not in str(details)
    assert "secret" not in str(details)


def test_no_raw_bytes_or_unsanitized_filename_reach_any_row(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    raw_filename = "../../etc/bob@example.com passwd\x00.txt"
    file_bytes = b"some file bytes, not PII, just payload data"
    body = _multipart_body(
        "b1", fields={"title": "Doc"}, filename=raw_filename, file_content=file_bytes
    )
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1")
    assert resp.status_code == 201, resp.text
    source = resp.json()["source"]

    stored_name = source["file"]["name"]
    assert stored_name != raw_filename
    assert "../" not in stored_name
    assert "\x00" not in stored_name
    assert "bob@example.com" not in stored_name
    assert stored_name == "[REDACTED_EMAIL] passwd.txt"

    # The version row's `content` is '' (TASK-0012 seam) -- never the raw
    # file bytes -- and every persisted row's repr is free of the raw
    # payload and the raw filename.
    (state,) = repo._sources.values()
    (version,) = state.versions
    assert version.content == ""
    assert version.file_name == stored_name

    serialized_state = repr(state) + repr(version) + repr(repo.audit_events)
    assert raw_filename not in serialized_state
    assert file_bytes.decode() not in serialized_state
    assert "bob@example.com" not in serialized_state


def test_upload_routes_never_call_request_form_or_take_uploadfile() -> None:
    import enterprise_support_agent.api.multipart_stream as multipart_stream_module
    import enterprise_support_agent.api.routes.knowledge as knowledge_module

    for module in (knowledge_module, multipart_stream_module):
        module_file = module.__file__
        assert module_file is not None
        with open(module_file, encoding="utf-8") as fh:
            source = ast.parse(fh.read())
        for node in ast.walk(source):
            if isinstance(node, ast.Attribute) and node.attr == "form":
                pytest.fail(f"{module.__name__} calls .form() somewhere -- request.form() is forbidden")
            if isinstance(node, ast.Name) and node.id == "UploadFile":
                pytest.fail(f"{module.__name__} references UploadFile -- forbidden by contracts §12.3")
            if isinstance(node, ast.Attribute) and node.attr == "UploadFile":
                pytest.fail(f"{module.__name__} references UploadFile -- forbidden by contracts §12.3")

    from enterprise_support_agent.ports.blob_store import BlobStore

    import inspect

    for name, member in inspect.getmembers(BlobStore):
        if name.startswith("_"):
            continue
        sig = None
        try:
            sig = inspect.signature(member)
        except (TypeError, ValueError):
            continue
        return_annotation = sig.return_annotation
        assert return_annotation is not bytes, f"BlobStore.{name} must not return bytes"


def test_train_on_a_file_source_is_409_and_creates_no_job(tmp_path) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    body = _multipart_body("b1", fields={"title": "Doc"})
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1")
    assert resp.status_code == 201
    source_id = resp.json()["source"]["id"]

    jobs_before = len(repo._sources[uuid.UUID(source_id)].jobs)
    train_resp = _editor(app).post(f"{_BASE}/sources/{source_id}/train")
    assert train_resp.status_code == 409, train_resp.text
    assert len(repo._sources[uuid.UUID(source_id)].jobs) == jobs_before
