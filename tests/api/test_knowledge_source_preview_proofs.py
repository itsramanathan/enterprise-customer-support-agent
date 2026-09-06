"""TASK-0013 endgame FIX 3 — the six preview claims, re-proposed on a CLEAN
proof file.

WHY THIS FILE EXISTS. `tests/api/test_knowledge_source_preview.py` is a
mutation surface within this task: it was written at 109ad9a (RED) and
touched again at 9b2e234 (GREEN). `tools.harness._assertions.classify_
amendment` compares the file's first and last in-task contents and reads
that pair as `weakened`, because
`test_preview_for_a_non_member_is_404_identical_to_a_nonexistent_agent`
dropped the assertion `missing_agent.status_code == 404`. The rewrite was
in fact a strengthening — the unknown-AGENT twin was replaced by an
unknown-WORKSPACE twin plus a third unknown-SOURCE twin plus a shared
envelope comparison, 2 assertions becoming 5, following
`tests/invariants/test_route_indistinguishability.py`'s own technique, and
an independent reviewer accepted it — but `risk.py verify` refuses a
`weakened` classification UNCONDITIONALLY, declared or not, and it is
right to: a declaration cannot make a weakening admissible, it can only
make one visible. So the six claims that rested on that file were parked
as accepted-risk rather than laundered through a `proof_amended`
declaration.

The remedy `risk.py`'s own error message prescribes, and the one TASK-0011
group (g) and TASK-0012's `test_parser_policy.py` set the precedent for:
re-propose the claims on a NEW file whose in-task history carries no
removal event. The six tests below are VERBATIM copies of the six in
`test_knowledge_source_preview.py` — not rewrites, not weakenings; the
originals stay exactly where they are and keep running. Nothing about the
non-member tenancy test moves here (it is not one of the six, and its own
claims are proven at HEAD by `test_route_indistinguishability.py`).

This file lands in exactly ONE commit, which is what keeps it clean:
`risk.py` only classifies an amendment when a proof is touched by more
than one of the task's commits. A RED-then-GREEN pair on this file would
itself be a removal event and would reproduce the very defect it is meant
to escape.

RED IS PROVEN AT THE PARENT, NOT ON THE BRANCH. The production code these
claims describe landed at 9b2e234, so these tests cannot fail at any
commit this branch can still add — a RED commit here would be theatre.
Instead the file is checked out into a scratchpad worktree at 109ad9a (the
task's own RED commit: `Settings.knowledge_preview_text_max_chars` and the
fake repository's preview support exist, the route does not) and run
there; the commit message records the failure count. That is the same
RED-at-parent evidence TASK-0011's reviewer required of every group.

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

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

# Deliberately small so truncation is provable without megabyte fixtures
# (EXP-0007: verify under the condition).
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


def test_preview_with_an_unknown_which_value_is_422() -> None:
    app, repository = _app_and_repo()
    source_id = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["v1"], active_index=0
    )

    resp = _client_for(app, EDITOR_USER_ID).get(_preview_url(source_id), params={"which": "published"})

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "validation_error"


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
