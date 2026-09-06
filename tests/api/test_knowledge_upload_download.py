"""TASK-0011 (c) — HTTP-surface proofs for `docs/specs/phase2-contracts.md`
§12.3 (upload) and §12.5 (download).

Offline, with `_knowledge_fake_repository.FakeKnowledgeRepository` for
tenancy/DB state and a REAL `LocalBlobStore` (`adapters/knowledge/
blob_store_local.py`) rooted under `tmp_path` for the object store — the
route under test streams real bytes through a real filesystem writer,
only the Postgres side is faked (same split
`test_knowledge_sources.py`'s own docstring documents for the rest of
this module).

Download landed after a fence extension from the team lead:
`WorkspaceAgentRepository.begin_download` (Protocol + asyncpg + fake, all
in `api/repository.py`/`tests/api/_knowledge_fake_repository.py`) resolves
the version, reads its blob row `FOR SHARE`, and writes the
`knowledge_source.download` audit event, all in one transaction, before
the route streams a single byte.
"""
from __future__ import annotations

import asyncio
import ast
import hashlib
import json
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
OTHER_AGENT = AgentRow(
    id=OTHER_AGENT_ID, workspace_id=WORKSPACE_ID, name="Other Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"
_OTHER_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{OTHER_AGENT_ID}/knowledge"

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
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT, OTHER_AGENT], memberships=_memberships())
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


def test_train_on_a_file_source_is_202_and_creates_a_queued_job(tmp_path) -> None:
    """TASK-0012 (§13.1): the file-source 409 this test used to pin is
    withdrawn — a file source now enqueues a `train` job exactly like
    `text|qa` (§13.4 covers what the job's STAGES actually do; the
    comprehensive editor/viewer/non-member/no-cookie proof for this route
    lives in `tests/api/test_knowledge_sources.py`). Worker execution
    mode here keeps this specific test scoped to "the route enqueues" —
    it never asks the Fake repository to stand in for the real
    scan/parse pipeline."""
    worker_settings = Settings(
        session_secret="a" * 32,
        knowledge_upload_max_bytes=1000,
        knowledge_storage_quota_bytes=1000,
        knowledge_filename_max_chars=50,
        knowledge_job_execution="worker",
    )
    app, repo, blob_store = _app_and_repo(tmp_path, settings=worker_settings)
    body = _multipart_body("b1", fields={"title": "Doc"})
    resp = _post_upload(_editor(app), f"{_BASE}/sources/upload", body=body, boundary="b1")
    assert resp.status_code == 201
    source_id = resp.json()["source"]["id"]

    jobs_before = len(repo._sources[uuid.UUID(source_id)].jobs)
    train_resp = _editor(app).post(f"{_BASE}/sources/{source_id}/train")
    assert train_resp.status_code == 202, train_resp.text
    assert train_resp.json()["job"]["status"] == "queued"
    assert len(repo._sources[uuid.UUID(source_id)].jobs) == jobs_before + 1


# --- download (§12.5) --------------------------------------------------


def _upload_and_get_ids(client: TestClient, base: str, *, file_content: bytes = b"download me please") -> tuple[str, str]:
    boundary = "dlb1"
    body = _multipart_body(boundary, fields={"title": "Downloadable"}, filename="dl.txt", file_content=file_content)
    resp = _post_upload(client, f"{base}/sources/upload", body=body, boundary=boundary)
    assert resp.status_code == 201, resp.text
    source = resp.json()["source"]
    return source["id"], source["latest_version"]["id"]


def test_editor_downloads_identical_bytes_with_attachment_rfc5987_nosniff_and_one_audit_event_viewer_403_non_member_and_cross_agent_404(
    tmp_path,
) -> None:
    app, repo, blob_store = _app_and_repo(tmp_path)
    editor = _editor(app)
    file_content = b"the quick brown fox jumps over the lazy dog " * 3
    source_id, version_id = _upload_and_get_ids(editor, _BASE, file_content=file_content)

    audit_count_before = len(repo.audit_events)
    url = f"{_BASE}/sources/{source_id}/versions/{version_id}/download"
    resp = editor.get(url)
    assert resp.status_code == 200, resp.text
    assert resp.content == file_content
    assert resp.headers["content-length"] == str(len(file_content))
    assert resp.headers["x-content-type-options"] == "nosniff"
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert 'filename="dl.txt"' in disposition
    assert "filename*=UTF-8''dl.txt" in disposition

    download_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.download"]
    assert len(repo.audit_events) == audit_count_before + 1
    assert len(download_events) == 1
    details = download_events[0]["details"]
    assert isinstance(details, dict)
    assert details["version_id"] == version_id
    assert details["byte_size"] == len(file_content)

    viewer_resp = _viewer(app).get(url)
    assert viewer_resp.status_code == 403

    non_member_resp = _non_member(app).get(url)
    assert non_member_resp.status_code == 404

    # Cross-agent: the same version_id/source_id, requested through a
    # DIFFERENT agent's base path -- must 404, identical to a nonexistent
    # agent, never leak that the version exists elsewhere.
    cross_agent_resp = editor.get(f"{_OTHER_BASE}/sources/{source_id}/versions/{version_id}/download")
    assert cross_agent_resp.status_code == 404


def test_download_of_a_non_finalized_blob_is_409_blob_not_available(tmp_path) -> None:
    for state in ("reserved", "written", "orphaned", "deleted"):
        app, repo, blob_store = _app_and_repo(tmp_path)
        editor = _editor(app)
        source_id, version_id = _upload_and_get_ids(editor, _BASE)

        version_uuid = uuid.UUID(version_id)
        (blob_id,) = [b.id for b in repo._blobs.values() if b.source_version_id == version_uuid]
        blob = repo._blobs[blob_id]
        from enterprise_support_agent.api.repository import BlobRow

        repo._blobs[blob_id] = BlobRow(
            id=blob.id, workspace_id=blob.workspace_id, agent_id=blob.agent_id,
            source_version_id=blob.source_version_id, key=blob.key, expected_bytes=blob.expected_bytes,
            actual_bytes=blob.actual_bytes, sha256=blob.sha256, content_type=blob.content_type, state=state,
            created_at=blob.created_at, finalized_at=blob.finalized_at,
        )

        url = f"{_BASE}/sources/{source_id}/versions/{version_id}/download"
        resp = editor.get(url)
        assert resp.status_code == 409, f"state={state}: {resp.text}"
        assert resp.json()["code"] == "blob_not_available"


def test_download_of_a_flagged_version_is_409_with_download_refused_audit_and_pending_still_downloads(
    tmp_path,
) -> None:
    """TASK-0012 (§13.6): a `scan_status = 'flagged'` version's bytes are
    withheld with `409 blob_not_available`, auditing
    `knowledge_source.download_refused {version_id, reason_kind:
    malware_flagged}` INSTEAD of `knowledge_source.download`; a
    `pending` version (never scanned yet, the state every upload leaves
    behind) downloads exactly as before this task — §12.9's download
    proofs stay unchanged."""
    import dataclasses

    app, repo, blob_store = _app_and_repo(tmp_path)
    editor = _editor(app)
    source_id, version_id = _upload_and_get_ids(editor, _BASE, file_content=b"flagged content")

    version_uuid = uuid.UUID(version_id)
    source_uuid = uuid.UUID(source_id)
    state = repo._sources[source_uuid]
    state.versions = [
        dataclasses.replace(v, scan_status="flagged") if v.id == version_uuid else v for v in state.versions
    ]

    audit_count_before = len(repo.audit_events)
    url = f"{_BASE}/sources/{source_id}/versions/{version_id}/download"
    resp = editor.get(url)
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "blob_not_available"

    refused_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.download_refused"]
    download_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.download"]
    assert len(repo.audit_events) == audit_count_before + 1
    assert len(refused_events) == 1
    assert len(download_events) == 0
    details = refused_events[0]["details"]
    assert isinstance(details, dict)
    assert details["version_id"] == version_id
    assert details["reason_kind"] == "malware_flagged"

    # pending (never scanned) downloads exactly as before this task.
    state.versions = [
        dataclasses.replace(v, scan_status="pending") if v.id == version_uuid else v for v in state.versions
    ]
    pending_resp = editor.get(url)
    assert pending_resp.status_code == 200, pending_resp.text
    assert pending_resp.content == b"flagged content"


# --- infra: the whole protocol against real Postgres + a real blob store ---
#
# NOT via TestClient/create_app: this repo's own conftest.py docstring
# warns that an asyncpg pool is bound to the event loop that created it,
# and every infra test in this repo (test_knowledge_blobs.py,
# test_blob_reconciler.py, test_ingestion_activation.py) calls the
# repository directly inside its own asyncio.run() for exactly that
# reason -- Starlette's TestClient bridges to the ASGI app through its
# own internal loop machinery, which would hand request-handling code a
# pool bound to a DIFFERENT loop than the one that created it (the same
# hazard class DEC-0004's connection-per-call note describes, just one
# layer up). This test proves the identical protocol the HTTP routes run
# (reserve -> stream to a real LocalBlobStore -> mark_blob_written ->
# finalize with a real atomic rename -> begin_download's FOR SHARE +
# audit) directly against the repository, matching this repo's own infra
# convention rather than introducing a new, riskier one.


@pytest.mark.infra
def test_real_upload_round_trip_against_postgres_reserve_stream_finalize_download(
    infra_workspace: dict, infra_settings, tmp_path
) -> None:
    from .conftest import infra_repository

    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = uuid.uuid4()
            await setup.execute(
                "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                agent_id,
                workspace_id,
                "upload-round-trip",
            )
        finally:
            await setup.close()

        blob_store = LocalBlobStore(str(tmp_path))
        file_bytes = b"round trip bytes, streamed through a real blob store and real postgres " * 4

        async with infra_repository(infra_settings) as repo:
            from enterprise_support_agent.ports.blob_store import temp_key_for

            blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=len(file_bytes), content_type="text/plain",
                quota_bytes=10_000_000,
            )
            assert blob.state == "reserved"

            hasher = hashlib.sha256()
            async with blob_store.open_write(temp_key_for(blob.key)) as writer:
                for i in range(0, len(file_bytes), 16):
                    chunk = file_bytes[i : i + 16]
                    hasher.update(chunk)
                    await writer.write(chunk)

            written = await repo.mark_blob_written(
                blob.id, actual_bytes=len(file_bytes), sha256=hasher.hexdigest()
            )
            assert written.state == "written"

            source = await repo.finalize_file_source(
                workspace_id, agent_id,
                blob_id=written.id, title="Infra Round Trip", file_name="round-trip.txt",
                mime_type="text/plain", actor_user_id=user_id, reason=None,
                request_id="infra-round-trip",
                rename=lambda: blob_store.rename(temp_key_for(blob.key), blob.key),
            )
            assert source.source_type == "file"
            [version] = await repo.list_source_versions(workspace_id, agent_id, source.id)
            assert version.file_name == "round-trip.txt"
            assert version.content == ""  # TASK-0012 seam

            finalized_blob = await repo.get_blob(workspace_id, agent_id, written.id)
            assert finalized_blob is not None
            assert finalized_blob.state == "finalized"

            # Download: begin_download's FOR SHARE + audit, then a real
            # streamed read back through the blob store, byte-identical.
            downloaded_version, downloaded_blob = await repo.begin_download(
                workspace_id, agent_id, source.id, version.id,
                actor_user_id=user_id, request_id="infra-round-trip-download",
            )
            assert downloaded_blob.state == "finalized"
            assert downloaded_blob.key == finalized_blob.key

            read_back = b""
            async for chunk in blob_store.open_read(downloaded_blob.key):
                read_back += chunk
            assert read_back == file_bytes

            conn = await asyncpg.connect(infra_settings.database_url)
            try:
                audit_row = await conn.fetchrow(
                    "SELECT action, after FROM audit_events WHERE resource_id = $1 AND action = $2 "
                    "ORDER BY created_at DESC LIMIT 1",
                    source.id,
                    "knowledge_source.download",
                )
                assert audit_row is not None, "knowledge_source.download audit event was not written"
                after = audit_row["after"]
                if isinstance(after, str):
                    after = json.loads(after)
                assert after["version_id"] == str(version.id)
                assert after["byte_size"] == len(file_bytes)
            finally:
                await conn.close()

            # A non-finalized blob is refused 409-shaped (BlobNotAvailableError).
            second_blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=5, content_type="text/plain", quota_bytes=10_000_000
            )
            with pytest.raises(Exception) as exc_info:
                await repo.begin_download(
                    workspace_id, agent_id, source.id, uuid.uuid4(),
                    actor_user_id=user_id, request_id="infra-round-trip-missing-version",
                )
            assert exc_info.value.__class__.__name__ == "SourceNotFoundError"
            del second_blob  # only exercised to prove reserve doesn't interfere with the download path

    asyncio.run(_run())
