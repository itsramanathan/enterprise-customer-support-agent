"""TASK-0013.1 — `docs/specs/phase2-contracts.md` §17.1/§17.2:
`GET .../knowledge/sources/{sid}/preview?which=latest|active`.

The route exists so the UI can label two *different* versions — "Latest
(not yet live)" and "Active (what the agent uses)" — and never show one
as the other. EXP-0010 (serving-pointer / derived rows) is the trap this
file is aimed at: `which=active` must resolve from
`knowledge_sources.active_version_id` alone, with no fallback to the
newest row when the pointer is absent, because a silent fallback is
precisely the lie the labelling rule forbids.

Runs fully offline against `FakeKnowledgeRepository` — no database, no
blob store, no network.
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

_NOW = datetime(2026, 8, 29, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")

EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e2")
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e3")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

# Deliberately small so truncation is provable without megabyte fixtures
# (EXP-0007: verify under the condition — the boundary cases below sit at
# `PREVIEW_CAP + 1` and below `PREVIEW_CAP`, never at a content length
# that could never truncate whatever the cap was).
PREVIEW_CAP = 50

SETTINGS = Settings(
    session_secret="a" * 32,
    knowledge_preview_text_max_chars=PREVIEW_CAP,
)


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=VIEWER_USER_ID, role="viewer"),
    ]


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT], memberships=_memberships())
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _preview_url(source_id: uuid.UUID, *, agent_id: uuid.UUID = AGENT_ID) -> str:
    return (
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{agent_id}"
        f"/knowledge/sources/{source_id}/preview"
    )


def test_preview_latest_returns_first_n_chars_and_the_version_number() -> None:
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID,
        contents=["v1 body", "v2 body"], active_index=0,
    )
    versions = repository._sources[source_id].versions

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "latest"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["which"] == "latest"
    assert body["version"] == 2
    assert body["version_id"] == str(versions[-1].id)
    assert body["text"] == "v2 body"
    assert body["truncated"] is False
    assert body["char_count"] == len("v2 body")


def test_preview_active_returns_the_active_version_not_the_latest() -> None:
    """The core latest-≠-active proof (EXP-0010).

    v1 is the serving pointer's target; v2 is staged and newer. A handler
    that ignores `which`, or that resolves "active" as "the newest row",
    fails one of the two assertions below.
    """
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID,
        contents=["the live answer", "the draft answer"], active_index=0,
    )
    versions = repository._sources[source_id].versions
    client = _client_for(app, EDITOR_USER_ID)

    active = client.get(_preview_url(source_id), params={"which": "active"})
    latest = client.get(_preview_url(source_id), params={"which": "latest"})

    assert active.status_code == 200, active.text
    assert active.json()["which"] == "active"
    assert active.json()["version"] == 1
    assert active.json()["version_id"] == str(versions[0].id)
    assert active.json()["text"] == "the live answer"

    assert latest.status_code == 200, latest.text
    assert latest.json()["which"] == "latest"
    assert latest.json()["version"] == 2
    assert latest.json()["version_id"] == str(versions[1].id)
    assert latest.json()["text"] == "the draft answer"


def test_preview_truncates_at_knowledge_preview_text_max_chars_and_reports_char_count() -> None:
    app, repository = _app_and_repo()
    over = "x" * (PREVIEW_CAP + 1)
    under = "y" * (PREVIEW_CAP - 1)
    over_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=[over], active_index=0
    )
    under_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=[under], active_index=0
    )
    client = _client_for(app, EDITOR_USER_ID)

    above = client.get(_preview_url(over_id), params={"which": "latest"}).json()
    assert above["text"] == "x" * PREVIEW_CAP
    assert len(above["text"]) == PREVIEW_CAP
    assert above["truncated"] is True
    # char_count is the length of the FULL stored text, not of `text`.
    assert above["char_count"] == PREVIEW_CAP + 1

    below = client.get(_preview_url(under_id), params={"which": "latest"}).json()
    assert below["text"] == under
    assert below["truncated"] is False
    assert below["char_count"] == PREVIEW_CAP - 1


def test_preview_active_with_no_active_version_is_409_conflict() -> None:
    app, repository = _app_and_repo()
    # Versions exist, but the serving pointer has never been moved. The
    # forbidden behaviour is answering with the latest row instead.
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["staged only"], active_index=None
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "active"})

    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "conflict"


def test_preview_latest_with_no_versions_is_409_conflict() -> None:
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=[], active_index=None
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "latest"})

    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "conflict"


def test_preview_with_an_unknown_which_value_is_422() -> None:
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["v1"], active_index=0
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "published"})

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "validation_error"


def test_preview_without_which_is_422() -> None:
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["v1"], active_index=0
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id))

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "validation_error"


def test_preview_as_viewer_is_200() -> None:
    """§5: viewer+ may read a source and its retrieval preview."""
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["v1"], active_index=0
    )

    resp = _client_for(app, VIEWER_USER_ID).get(_preview_url(source_id), params={"which": "active"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["text"] == "v1"


def test_preview_for_a_non_member_is_404_identical_to_a_nonexistent_agent() -> None:
    """§5/§17.1: non-membership is a 404 indistinguishable from a workspace
    nobody has ever heard of, on every verb including preview.

    The twin here is an unknown *workspace*, not an unknown agent: I2
    (`tests/invariants/test_route_indistinguishability.py`) fixes the
    membership gate as the first thing that runs, so a non-member never
    reaches the agent or the source at all and cannot tell whether either
    exists. The second assertion is that same property from the source's
    side — a non-member's answer must not move when the source is real.
    """
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["v1"], active_index=0
    )
    # I2's technique: the SAME url, two repositories — one where the
    # workspace/agent/source all exist but the caller is not a member, one
    # where nothing exists at all. Comparing across a differing workspace_id
    # instead would only prove the envelope echoes the id the caller sent.
    empty_app = create_app(SETTINGS, now=lambda: _NOW)
    empty_app.dependency_overrides[get_repository_for_tenancy] = lambda: FakeKnowledgeRepository(
        agents=[], memberships=[]
    )

    non_member = _client_for(app, NON_MEMBER_USER_ID).get(
        _preview_url(source_id), params={"which": "active"}
    )
    unknown_ws = _client_for(empty_app, NON_MEMBER_USER_ID).get(
        _preview_url(source_id), params={"which": "active"}
    )
    non_member_missing_source = _client_for(app, NON_MEMBER_USER_ID).get(
        _preview_url(uuid.uuid4()), params={"which": "active"}
    )

    assert non_member.status_code == 404, non_member.text
    assert unknown_ws.status_code == 404, unknown_ws.text
    assert non_member_missing_source.status_code == 404

    # request_id differs per request by design; everything else must match.
    def _envelope(resp: object) -> dict[str, object]:
        return {k: v for k, v in resp.json().items() if k != "request_id"}  # type: ignore[attr-defined]

    assert _envelope(non_member) == _envelope(unknown_ws)
    assert _envelope(non_member) == _envelope(non_member_missing_source)


def test_preview_without_a_cookie_is_401() -> None:
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["v1"], active_index=0
    )

    resp = TestClient(app).get(_preview_url(source_id), params={"which": "active"})

    assert resp.status_code == 401, resp.text
    assert resp.json()["code"] == "unauthenticated"


def test_preview_of_a_flagged_file_version_still_returns_text() -> None:
    """§13.6 refuses the raw-byte *download* of a flagged version, and
    §13.5 leaves a flagged active version serving. Preview is neither a
    byte download nor a deactivation, so it answers 200."""
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, source_type="file",
        contents=["extracted text of a flagged upload"], active_index=0,
        scan_status="flagged", file_name="report.pdf",
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "active"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["text"] == "extracted text of a flagged upload"


def test_preview_of_an_unparsed_file_version_returns_empty_text_not_an_error() -> None:
    """INV-KNOW-0002: an uploaded-but-not-yet-trained file version has
    `content = ''`. That is a legitimate empty preview the UI renders as
    "not parsed yet" — never an error, and never a silent fallback to
    some other version's text."""
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, source_type="file",
        contents=["already parsed v1", ""], active_index=0,
        scan_status="clean", file_name="new.pdf",
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "latest"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["version"] == 2
    assert body["text"] == ""
    assert body["char_count"] == 0
    assert body["truncated"] is False
