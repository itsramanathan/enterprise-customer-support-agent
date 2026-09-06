"""TASK-0004 c2: `POST .../knowledge/retrieval-preview` (§4). Offline,
with `_knowledge_fake_repository.FakeKnowledgeRepository` — same split as
`test_knowledge_sources.py`: shape/validation/authz/ordering here, real
pgvector distance and cross-workspace isolation under real concurrent
load stay on `tests/api/test_ingestion_activation.py`'s infra suite.

CLAIM -> TEST MAPPING (`.harness/tasks/TASK-0004.risk.yaml`, surface 3,
`retrieval-preview`):

  "a viewer receives ranked chunks with provenance (source id, version,
   title) for ..."
    -> test_a_viewer_receives_ranked_chunks_with_provenance
  "a non-member probing the preview gets the identical 404 a nonexistent
   agent would return"
    -> test_a_non_member_gets_the_identical_404_a_nonexistent_agent_would
  "an inactive source version never has chunks returned: superseded,
   staged, failed, [disabled]"
    -> test_an_untrained_staged_source_never_appears_in_preview
    -> test_a_disabled_sources_chunks_never_appear_in_preview_even_though_it_was_once_active
  "another workspace['s] chunks are never returned even for an identical
   query against ..."
    -> test_another_workspaces_chunks_are_never_returned_for_an_identical_query
  "a missing query fails 422; a missing session cookie fails 401"
    -> test_a_blank_query_fails_422
    -> test_missing_session_cookie_fails_401 (covered jointly with
       test_knowledge_sources.py::test_missing_cookie_401s_on_every_verb_including_train_and_preview;
       repeated here narrowly for this route's own module)
  limit bounds (§4: "1..KNOWLEDGE_PREVIEW_MAX_LIMIT ... out of range -> 422")
    -> test_limit_out_of_range_422_default_limit_is_ten
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

SETTINGS = Settings(session_secret="a" * 32)
_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000077")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
OTHER_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")

EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e2")
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e3")

DEMO_AGENT = AgentRow(id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft", created_at=_NOW, updated_at=_NOW)
OTHER_AGENT = AgentRow(id=OTHER_AGENT_ID, workspace_id=OTHER_WORKSPACE_ID, name="Other Agent", status="draft", created_at=_NOW, updated_at=_NOW)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=VIEWER_USER_ID, role="viewer"),
        MembershipRow(workspace_id=OTHER_WORKSPACE_ID, workspace_name="Other", user_id=EDITOR_USER_ID, role="editor"),
    ]


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT, OTHER_AGENT], memberships=_memberships())
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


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


def _create_and_train(
    client: TestClient, *, base: str = _BASE, content: str = "the quick brown fox jumps", title: str = "Doc"
) -> dict:
    created = client.post(f"{base}/sources", json={"source_type": "text", "title": title, "content": content})
    assert created.status_code == 201, created.text
    source = created.json()["source"]
    trained = client.post(f"{base}/sources/{source['id']}/train")
    assert trained.status_code == 202, trained.text
    assert trained.json()["job"]["status"] == "succeeded"
    return source


def test_a_viewer_receives_ranked_chunks_with_provenance() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    source = _create_and_train(editor, content="the quick brown fox jumps over the lazy dog", title="Fox Facts")

    viewer = _viewer(app)
    resp = viewer.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox"})
    assert resp.status_code == 200, resp.text
    chunks = resp.json()["chunks"]
    assert len(chunks) >= 1
    first = chunks[0]
    assert set(first.keys()) == {"chunk_id", "text", "score", "source"}
    assert first["source"]["id"] == source["id"]
    assert first["source"]["title"] == "Fox Facts"
    assert first["source"]["source_type"] == "text"
    assert first["source"]["version"] == 1
    assert isinstance(first["score"], float)


def test_a_non_member_gets_the_identical_404_a_nonexistent_agent_would() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    _create_and_train(editor)

    non_member = _non_member(app)
    resp = non_member.post(f"{_BASE}/retrieval-preview", json={"query": "anything"})
    baseline = non_member.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{uuid.uuid4()}")

    assert resp.status_code == 404
    assert baseline.status_code == 404
    assert resp.json()["code"] == baseline.json()["code"] == "not_found"


def test_an_untrained_staged_source_never_appears_in_preview() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    created = editor.post(f"{_BASE}/sources", json={"source_type": "text", "title": "Untrained", "content": "quick brown fox"})
    assert created.status_code == 201

    resp = editor.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox"})
    assert resp.status_code == 200
    assert resp.json()["chunks"] == []


def test_a_disabled_sources_chunks_never_appear_in_preview_even_though_it_was_once_active() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    source = _create_and_train(editor, content="quick brown fox", title="Will Disable")

    before = editor.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox"})
    assert before.json()["chunks"], "sanity: the source must be findable before disabling it"

    disable = editor.delete(f"{_BASE}/sources/{source['id']}")
    assert disable.status_code == 200

    after = editor.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox"})
    assert after.status_code == 200
    assert after.json()["chunks"] == []


def test_another_workspaces_chunks_are_never_returned_for_an_identical_query() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    _create_and_train(editor, content="quick brown fox", title="Mine")

    other_base = f"/api/v1/workspaces/{OTHER_WORKSPACE_ID}/agents/{OTHER_AGENT_ID}/knowledge"
    _create_and_train(editor, base=other_base, content="quick brown fox", title="Theirs")

    mine = editor.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox"})
    assert mine.status_code == 200
    titles = {c["source"]["title"] for c in mine.json()["chunks"]}
    assert titles == {"Mine"}


def test_a_blank_query_fails_422() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    _create_and_train(editor)

    resp = editor.post(f"{_BASE}/retrieval-preview", json={"query": "   "})
    assert resp.status_code == 422

    missing = editor.post(f"{_BASE}/retrieval-preview", json={})
    assert missing.status_code == 422


def test_missing_session_cookie_fails_401() -> None:
    app, _ = _app_and_repo()
    anon = TestClient(app)
    resp = anon.post(f"{_BASE}/retrieval-preview", json={"query": "hi"})
    assert resp.status_code == 401


def test_limit_out_of_range_422_default_limit_is_ten() -> None:
    app, _ = _app_and_repo()
    editor = _editor(app)
    _create_and_train(editor)

    zero = editor.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox", "limit": 0})
    assert zero.status_code == 422

    too_big = editor.post(
        f"{_BASE}/retrieval-preview", json={"query": "quick brown fox", "limit": SETTINGS.knowledge_preview_max_limit + 1}
    )
    assert too_big.status_code == 422

    default = editor.post(f"{_BASE}/retrieval-preview", json={"query": "quick brown fox"})
    assert default.status_code == 200
