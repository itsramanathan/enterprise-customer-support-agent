"""TASK-0004 c2: HTTP-surface proofs for `docs/specs/phase2-contracts.md`
§4/§5/§6/§6.1 — source CRUD (§6 GET/POST/PUT/DELETE .../knowledge/sources)
and train+jobs (§6 POST .../train, GET .../jobs/{job_id}). Offline, with
`_knowledge_fake_repository.FakeKnowledgeRepository` — no live Postgres;
that lives on `tests/api/test_ingestion_activation.py`'s `@pytest.mark.infra`
suite (`FOR UPDATE` locking, real concurrent writes, real pgvector
distance are NOT provable by a fake, so they aren't claimed here).

CLAIM -> TEST MAPPING (`.harness/tasks/TASK-0004.risk.yaml`, surfaces 1 & 2):

Surface 1 (knowledge-source-write):
  "a builder can create, edit, and disable a text and a qa source; each
   mutation writes an audit event in the same transaction"
    -> test_an_editor_can_create_edit_and_disable_a_text_source_with_one_audit_event_per_mutation
    -> test_an_editor_can_create_edit_and_disable_a_qa_source_with_one_audit_event_per_mutation
  "a viewer ... gets 403 for create, edit, and disable; the sources list
   stays readable to them"
    -> test_a_viewer_gets_403_on_every_mutating_verb_but_can_still_list_and_read
  "a non-member gets the identical 404 a nonexistent agent would return,
   for every verb on this surface"
    -> test_a_non_member_gets_the_identical_404_a_nonexistent_agent_would_on_every_verb
  "a disabled source never has new content accepted -- edit and train on
   it are rejected with 409"
    -> test_a_disabled_source_rejects_edit_with_409
    -> test_a_disabled_source_rejects_a_second_disable_with_409
  "missing content or missing source_type fails 422; ... a source_type
   the UI does not offer is rejected"
    -> test_missing_content_missing_source_type_and_unknown_source_type_422
       (the unknown-type leg posts `rss`; it used to post `url`, which
       TASK-0016 §16.1 made a SUPPORTED type -- see the next entry)
  TASK-0016 §16.1, NOT a TASK-0004 claim: "a url source without a
   crawl_config is refused 422" -- carried here because it is the split-off
   url leg of the test above, kept next to its siblings
    -> test_url_source_without_crawl_config_is_refused_422_because_crawl_config_is_required
  "content above the documented size limit is rejected at the API"
    -> test_oversized_content_is_rejected_422_below_ui_shape
  "qa on a text source / missing qa for a qa source" (§6 422 rules)
    -> test_qa_on_text_source_and_missing_qa_for_qa_source_422
  §6.1 paging ("adopts the agents-list amendment verbatim")
    -> test_sources_paging_no_params_is_unbounded_no_total_paginated_path_has_total_and_offset_requires_limit

Surface 2 (ingestion-train-activate):
  "a builder can trigger train and poll the job to succeeded; preview
   then returns ..." (poll half; preview half is test_retrieval_preview.py)
    -> test_train_activates_the_new_version_and_the_job_is_pollable_to_succeeded
  "a viewer gets 403 triggering train; a non-member gets the identical
   404"
    -> test_a_viewer_gets_403_on_train_a_non_member_gets_404
  "a missing session cookie on train fails 401; ... malformed user_id ...
   never a 500" (below-UI shape)
    -> test_missing_cookie_401s_on_every_verb_including_train_and_preview
    -> test_malformed_user_id_in_cookie_fails_401_never_500
  "a disabled source ... train ... rejected with 409" (surface 2's own
   restatement of surface 1's illegal transition)
    -> test_train_on_a_disabled_source_is_rejected_409
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

SETTINGS = Settings(session_secret="a" * 32)
_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000098")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")

EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e2")
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e3")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=VIEWER_USER_ID, role="viewer"),
    ]


def _app_and_repo(settings: Settings = SETTINGS) -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT], memberships=_memberships())
    app = create_app(settings, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


WORKER_SETTINGS = Settings(session_secret="a" * 32, knowledge_job_execution="worker")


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


def _create_text_source(client: TestClient, *, content: str = "hello world " * 5, title: str = "Doc 1") -> dict:
    resp = client.post(f"{_BASE}/sources", json={"source_type": "text", "title": title, "content": content})
    assert resp.status_code == 201, resp.text
    return resp.json()["source"]


def _create_qa_source(client: TestClient, *, title: str = "FAQ 1") -> dict:
    resp = client.post(
        f"{_BASE}/sources",
        json={"source_type": "qa", "title": title, "qa": [{"question": "Q1?", "answer": "A1."}]},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["source"]


# --- surface 1: source CRUD -------------------------------------------


def test_an_editor_can_create_edit_and_disable_a_text_source_with_one_audit_event_per_mutation() -> None:
    app, repo = _app_and_repo()
    client = _editor(app)

    source = _create_text_source(client)
    assert source["source_type"] == "text"
    assert source["status"] == "staged"
    assert source["latest_version"]["version"] == 1

    edit = client.put(f"{_BASE}/sources/{source['id']}", json={"content": "updated content " * 5})
    assert edit.status_code == 200, edit.text
    assert edit.json()["source"]["latest_version"]["version"] == 2

    title_edit = client.put(f"{_BASE}/sources/{source['id']}", json={"title": "Renamed"})
    assert title_edit.status_code == 200
    assert title_edit.json()["source"]["title"] == "Renamed"

    disable = client.delete(f"{_BASE}/sources/{source['id']}")
    assert disable.status_code == 200
    assert disable.json()["source"]["status"] == "disabled"

    actions = [e["action"] for e in repo.audit_events]
    assert actions == [
        "knowledge_source.create",
        "knowledge_source.new_version",
        "knowledge_source.update",
        "knowledge_source.disable",
    ]


def test_an_editor_can_create_edit_and_disable_a_qa_source_with_one_audit_event_per_mutation() -> None:
    app, repo = _app_and_repo()
    client = _editor(app)

    source = _create_qa_source(client)
    assert source["source_type"] == "qa"

    edit = client.put(
        f"{_BASE}/sources/{source['id']}",
        json={"qa": [{"question": "Q2?", "answer": "A2."}]},
    )
    assert edit.status_code == 200, edit.text

    disable = client.delete(f"{_BASE}/sources/{source['id']}")
    assert disable.status_code == 200

    actions = [e["action"] for e in repo.audit_events]
    assert actions == ["knowledge_source.create", "knowledge_source.new_version", "knowledge_source.disable"]


def test_a_viewer_gets_403_on_every_mutating_verb_but_can_still_list_and_read() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    viewer = _viewer(app)

    source = _create_text_source(editor)

    assert viewer.post(f"{_BASE}/sources", json={"source_type": "text", "title": "x", "content": "y" * 10}).status_code == 403
    assert viewer.put(f"{_BASE}/sources/{source['id']}", json={"title": "nope"}).status_code == 403
    assert viewer.delete(f"{_BASE}/sources/{source['id']}").status_code == 403
    assert viewer.post(f"{_BASE}/sources/{source['id']}/train").status_code == 403

    assert viewer.get(f"{_BASE}/sources").status_code == 200
    assert viewer.get(f"{_BASE}/sources/{source['id']}").status_code == 200


def test_a_non_member_gets_the_identical_404_a_nonexistent_agent_would_on_every_verb() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    non_member = _non_member(app)

    source = _create_text_source(editor)
    unknown_agent_base = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{uuid.uuid4()}/knowledge"

    baseline_404 = non_member.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{uuid.uuid4()}")
    assert baseline_404.status_code == 404

    checks = [
        ("GET", f"{_BASE}/sources", None),
        ("POST", f"{_BASE}/sources", {"source_type": "text", "title": "x", "content": "y" * 10}),
        ("GET", f"{_BASE}/sources/{source['id']}", None),
        ("PUT", f"{_BASE}/sources/{source['id']}", {"title": "nope"}),
        ("DELETE", f"{_BASE}/sources/{source['id']}", None),
        ("POST", f"{_BASE}/sources/{source['id']}/train", None),
        ("GET", f"{_BASE}/jobs/{uuid.uuid4()}", None),
        ("POST", f"{_BASE}/retrieval-preview", {"query": "hi"}),
    ]
    for method, url, body in checks:
        resp = non_member.request(method, url, json=body)
        assert resp.status_code == 404, f"{method} {url} -> {resp.status_code}"
        assert resp.json()["code"] == baseline_404.json()["code"] == "not_found"

        # And the same shape via an agent id that genuinely doesn't exist
        # in this workspace at all (cross-agent, not just cross-role).
        cross_url = url.replace(_BASE, unknown_agent_base)
        cross_resp = non_member.request(method, cross_url, json=body)
        assert cross_resp.status_code == 404


def test_a_disabled_source_rejects_edit_with_409() -> None:
    app, _ = _app_and_repo()
    client = _editor(app)
    source = _create_text_source(client)
    client.delete(f"{_BASE}/sources/{source['id']}")

    edit = client.put(f"{_BASE}/sources/{source['id']}", json={"content": "new content " * 5})
    assert edit.status_code == 409, edit.text
    assert edit.json()["code"] == "conflict"


def test_a_disabled_source_rejects_a_second_disable_with_409() -> None:
    app, _ = _app_and_repo()
    client = _editor(app)
    source = _create_text_source(client)
    client.delete(f"{_BASE}/sources/{source['id']}")

    second = client.delete(f"{_BASE}/sources/{source['id']}")
    assert second.status_code == 409
    assert second.json()["code"] == "conflict"


def test_missing_content_missing_source_type_and_unknown_source_type_422() -> None:
    """The third leg posts a source_type NO version of the UI has ever
    offered. It used to post `url`, which was unsupported when TASK-0004
    wrote this test and became a supported type in TASK-0016 (§16.1); from
    then on that leg was refused for a different reason (no `crawl_config`)
    and proved nothing about unknown types. The url leg now lives in
    `test_url_source_without_crawl_config_is_refused_422_because_crawl_config_is_required`."""
    app, _ = _app_and_repo()
    client = _editor(app)

    missing_content = client.post(f"{_BASE}/sources", json={"source_type": "text", "title": "x"})
    assert missing_content.status_code == 422

    missing_type = client.post(f"{_BASE}/sources", json={"title": "x", "content": "hello"})
    assert missing_type.status_code == 422

    unknown_type = client.post(
        f"{_BASE}/sources", json={"source_type": "rss", "title": "x", "content": "hello"}
    )
    assert unknown_type.status_code == 422, unknown_type.text
    assert any(
        "source_type" in " ".join(str(part) for part in err["loc"]) or "source_type" in err["msg"]
        for err in unknown_type.json()["details"]["errors"]
    ), unknown_type.text


# A crawl_config valid in every field (§16.1) -- the same shape
# tests/api/test_crawl_config_validation.py's `_config()` builds. Inlined
# rather than imported: test modules do not import each other here.
_VALID_CRAWL_CONFIG: dict[str, object] = {
    "seed_urls": ["https://example.com/docs"],
    "sitemap_urls": [],
    "allowed_domains": ["example.com"],
    "path_rules": {"allow": [], "deny": []},
    "max_pages": 50,
    "max_depth": 2,
    "allowed_ports": [],
    "schedule_enabled": True,
    "schedule_hours": 24,
}


def test_url_source_without_crawl_config_is_refused_422_because_crawl_config_is_required() -> None:
    """TASK-0016 §16.1 -- the split-off url leg of the test above.

    `url` IS a supported source_type, so a url body is not refused for
    being unknown. It is refused because a url source's content arrives from
    a SYNC, never from the request body, and the crawl that produces it
    needs a `crawl_config`: `CreateSourceBody._validate` requires one. The
    test asserts the REASON (the 422's `msg` names `crawl_config`), and then
    proves the type itself is accepted by posting the same body with a valid
    crawl_config and reading a 201 -- without that second half this test
    could pass against a route that still refused `url` outright."""
    app, _ = _app_and_repo()
    client = _editor(app)

    without_config = client.post(f"{_BASE}/sources", json={"source_type": "url", "title": "x"})
    assert without_config.status_code == 422, without_config.text
    messages = [err["msg"] for err in without_config.json()["details"]["errors"]]
    assert any("crawl_config is required for a url source" in msg for msg in messages), messages

    with_config = client.post(
        f"{_BASE}/sources",
        json={"source_type": "url", "title": "x", "crawl_config": _VALID_CRAWL_CONFIG},
    )
    assert with_config.status_code == 201, with_config.text
    assert with_config.json()["source"]["source_type"] == "url"


def test_oversized_content_is_rejected_422_below_ui_shape() -> None:
    """`trust.below_ui_reachable: true` (surface 1): the UI's textarea
    never produces content this large; a raw API caller can."""
    app, _ = _app_and_repo()
    client = _editor(app)

    oversized = "x" * (SETTINGS.knowledge_max_content_chars + 1)
    resp = client.post(f"{_BASE}/sources", json={"source_type": "text", "title": "x", "content": oversized})
    assert resp.status_code == 422, resp.text


def test_qa_on_text_source_and_missing_qa_for_qa_source_422() -> None:
    app, _ = _app_and_repo()
    client = _editor(app)

    qa_on_text = client.post(
        f"{_BASE}/sources",
        json={"source_type": "text", "title": "x", "content": "hello", "qa": [{"question": "q", "answer": "a"}]},
    )
    assert qa_on_text.status_code == 422

    missing_qa = client.post(f"{_BASE}/sources", json={"source_type": "qa", "title": "x"})
    assert missing_qa.status_code == 422


# --- surface 2: ingestion job + atomic activation -----------------------


def test_train_activates_the_new_version_and_the_job_is_pollable_to_succeeded() -> None:
    app, repo = _app_and_repo()
    client = _editor(app)
    source = _create_text_source(client)

    train = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert train.status_code == 202, train.text
    job = train.json()["job"]
    assert job["status"] == "succeeded", job

    polled = client.get(f"{_BASE}/jobs/{job['id']}")
    assert polled.status_code == 200
    assert polled.json()["job"]["status"] == "succeeded"

    refreshed = client.get(f"{_BASE}/sources/{source['id']}")
    assert refreshed.json()["source"]["status"] == "active"
    assert refreshed.json()["source"]["active_version"]["version"] == 1

    assert "knowledge.train" in [e["action"] for e in repo.audit_events]


def test_job_json_carries_failure_kind_null_on_success_and_the_translated_kind_on_failure() -> None:
    """TASK-0012 (d) follow-up (group (g) finding): `_serialize_job` now
    exposes the closed-set `failure_kind` directly — a client no longer
    has to infer it by matching `error`'s static translated sentence.
    `inject_failure` (the dev/test-only opt-in `test_knowledge_train_
    failure_injection.py` documents) is the seam used here to get a real
    failed job without a file source."""
    injection_settings = Settings(
        session_secret="a" * 32,
        environment=Environment.test,
        knowledge_ingestion_failure_injection=True,
    )
    app, _ = _app_and_repo(injection_settings)
    client = _editor(app)
    source = _create_text_source(client)

    succeeded = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert succeeded.status_code == 202, succeeded.text
    succeeded_job = succeeded.json()["job"]
    assert succeeded_job["status"] == "succeeded"
    assert succeeded_job["failure_kind"] is None

    failed = client.post(f"{_BASE}/sources/{source['id']}/train", json={"inject_failure": True})
    assert failed.status_code == 202, failed.text
    failed_job = failed.json()["job"]
    assert failed_job["status"] == "failed"
    assert failed_job["failure_kind"] == "injected_failure"

    polled = client.get(f"{_BASE}/jobs/{failed_job['id']}")
    assert polled.status_code == 200
    assert polled.json()["job"]["failure_kind"] == "injected_failure"


def test_a_viewer_gets_403_on_train_a_non_member_gets_404() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    viewer = _viewer(app)
    non_member = _non_member(app)
    source = _create_text_source(editor)

    assert viewer.post(f"{_BASE}/sources/{source['id']}/train").status_code == 403
    resp = non_member.post(f"{_BASE}/sources/{source['id']}/train")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


def test_train_on_a_disabled_source_is_rejected_409() -> None:
    app, _ = _app_and_repo()
    client = _editor(app)
    source = _create_text_source(client)
    client.delete(f"{_BASE}/sources/{source['id']}")

    resp = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


def _upload_multipart_body(*, title: str = "Doc") -> bytes:
    boundary = "fsb1"
    return (
        f'--{boundary}\r\nContent-Disposition: form-data; name="title"\r\n\r\n{title}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="report.txt"\r\n'
        "Content-Type: text/plain\r\n\r\nhello world\r\n"
        f"--{boundary}--\r\n"
    ).encode()


def test_train_on_a_file_source_is_202_for_editor_403_viewer_404_non_member_401_no_cookie(tmp_path) -> None:
    """TASK-0012 (§13.1): the file-source 409 TASK-0011 put on this route
    is withdrawn — a file source now enqueues a `train` job exactly like
    `text|qa` (§13.4 covers what the job's stages do; see
    `tests/api/test_knowledge_file_processing.py` for that). Worker
    execution mode keeps this specific test scoped to the route's auth
    shape, never asking the Fake repository to stand in for the real
    scan/parse pipeline."""
    from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
    from enterprise_support_agent.api.routes.knowledge import get_blob_store

    settings = Settings(session_secret="a" * 32, knowledge_job_execution="worker")
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT], memberships=_memberships())
    blob_store = LocalBlobStore(str(tmp_path))
    app = create_app(settings, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    app.dependency_overrides[get_blob_store] = lambda: blob_store

    editor = _editor(app)
    body = _upload_multipart_body()
    upload_resp = editor.post(
        f"{_BASE}/sources/upload",
        content=body,
        headers={"content-type": "multipart/form-data; boundary=fsb1"},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    source_id = upload_resp.json()["source"]["id"]

    train_resp = editor.post(f"{_BASE}/sources/{source_id}/train")
    assert train_resp.status_code == 202, train_resp.text
    assert train_resp.json()["job"]["status"] == "queued"

    assert _viewer(app).post(f"{_BASE}/sources/{source_id}/train").status_code == 403
    non_member_resp = _non_member(app).post(f"{_BASE}/sources/{source_id}/train")
    assert non_member_resp.status_code == 404

    no_cookie_resp = TestClient(app).post(f"{_BASE}/sources/{source_id}/train")
    assert no_cookie_resp.status_code == 401


# --- TASK-0010 group (c): execution-mode gating (contracts §11.3/§11.4) ---


def test_train_in_worker_mode_returns_202_queued_and_runs_no_stage_code() -> None:
    app, repo = _app_and_repo(WORKER_SETTINGS)
    client = _editor(app)
    source = _create_text_source(client)

    train = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert train.status_code == 202, train.text
    job = train.json()["job"]
    assert job["status"] == "queued", job

    assert repo.calls == [], repo.calls


def test_train_twice_in_worker_mode_supersedes_the_first_queued_job() -> None:
    app, repo = _app_and_repo(WORKER_SETTINGS)
    client = _editor(app)
    source = _create_text_source(client)

    first = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert first.status_code == 202, first.text
    first_job = first.json()["job"]

    second = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert second.status_code == 202, second.text
    second_job = second.json()["job"]
    assert second_job["status"] == "queued"

    polled_first = client.get(f"{_BASE}/jobs/{first_job['id']}")
    assert polled_first.status_code == 200
    assert polled_first.json()["job"]["status"] == "superseded"


def test_train_while_running_in_worker_mode_is_rejected_409() -> None:
    app, repo = _app_and_repo(WORKER_SETTINGS)
    client = _editor(app)
    source = _create_text_source(client)

    first = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert first.status_code == 202, first.text
    first_job_id = first.json()["job"]["id"]

    # Claim the queued job out from under the route so it becomes
    # `running`, matching the contract's "409 only while running" rule.
    import asyncio
    import uuid as _uuid

    asyncio.run(
        repo.claim_job(
            _uuid.UUID(first_job_id), lease_owner="test", lease_seconds=60, queue=WORKER_SETTINGS.knowledge_job_queue
        )
    )

    second = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert second.status_code == 409
    assert second.json()["code"] == "conflict"


def test_missing_cookie_401s_on_every_verb_including_train_and_preview() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    source = _create_text_source(editor)
    anon = TestClient(app)

    checks = [
        ("GET", f"{_BASE}/sources", None),
        ("POST", f"{_BASE}/sources", {"source_type": "text", "title": "x", "content": "y" * 10}),
        ("GET", f"{_BASE}/sources/{source['id']}", None),
        ("PUT", f"{_BASE}/sources/{source['id']}", {"title": "nope"}),
        ("DELETE", f"{_BASE}/sources/{source['id']}", None),
        ("POST", f"{_BASE}/sources/{source['id']}/train", None),
        ("GET", f"{_BASE}/jobs/{uuid.uuid4()}", None),
        ("POST", f"{_BASE}/retrieval-preview", {"query": "hi"}),
    ]
    for method, url, body in checks:
        resp = anon.request(method, url, json=body)
        assert resp.status_code == 401, f"{method} {url} -> {resp.status_code}"


def test_malformed_user_id_in_cookie_fails_401_never_500() -> None:
    """§6: "including a malformed `user_id` in the cookie (fail-closed
    401, never a 500)" — below-UI shape a raw API caller can produce by
    tampering with the cookie; the UI never constructs a session token by
    hand."""
    app, _ = _app_and_repo()
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, "not-a-valid-session-token")

    resp = client.get(f"{_BASE}/sources")
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthenticated"


# --- §6.1 paging (adopts the agents-list amendment verbatim) -----------


def test_sources_paging_no_params_is_unbounded_no_total_paginated_path_has_total_and_offset_requires_limit() -> None:
    app, _ = _app_and_repo()
    client = _editor(app)
    for i in range(3):
        _create_text_source(client, title=f"Doc {i}")

    unpaginated = client.get(f"{_BASE}/sources")
    assert unpaginated.status_code == 200
    assert len(unpaginated.json()["sources"]) == 3
    assert "total" not in unpaginated.json()

    paginated = client.get(f"{_BASE}/sources?limit=2")
    assert paginated.status_code == 200
    body = paginated.json()
    assert len(body["sources"]) == 2
    assert body["total"] == 3

    offset_only = client.get(f"{_BASE}/sources?offset=1")
    assert offset_only.status_code == 422

    too_big = client.get(f"{_BASE}/sources?limit=999999")
    assert too_big.status_code == 422
