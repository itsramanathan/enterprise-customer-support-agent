"""TASK-0015.4 — the sync endpoint's HTTP surface (`docs/specs/
phase2-contracts.md` §15.6, ADR 0003 rule 4):

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sync

Five claims, all offline against `_knowledge_fake_repository.
FakeKnowledgeRepository` — every one of them is a decision the ROUTE makes
(who may call it, which sources it fans out to, what it answers, whether it
audits, whether it runs anything), and none of them is a database fact. The
SQL half of the same feature is `test_knowledge_pages_repository.py`'s
`test_enqueue_agent_syncs_covers_url_sources_once_and_reports_already_queued`
(infra, TASK-0015.2); this file deliberately does not restate it.

`test_sync_requires_admin` exercises EVERY role in `api/tenancy.py`'s
`ROLE_LEVELS`, not just `viewer`: a test that only checked `viewer` would
pass an implementation that gated on `require_membership("editor")`, which
is the single most likely way to get this route's authz wrong.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, IngestionJobRow, MembershipRow
from enterprise_support_agent.api.tenancy import ROLE_LEVELS, get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

_NOW = datetime(2026, 8, 30, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b1")
FOREIGN_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b2")

USER_IDS = {
    "viewer": uuid.UUID("00000000-0000-0000-0000-0000000000c0"),
    "editor": uuid.UUID("00000000-0000-0000-0000-0000000000c1"),
    "admin": uuid.UUID("00000000-0000-0000-0000-0000000000c2"),
    "owner": uuid.UUID("00000000-0000-0000-0000-0000000000c3"),
}
NON_MEMBER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000c9")

SETTINGS = Settings(session_secret="a" * 32)

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)
# Exists, but in a workspace the caller is not a member of. §15.6: the
# answer must be byte-identical to the answer for an agent id that names
# nothing at all.
FOREIGN_AGENT = AgentRow(
    id=FOREIGN_AGENT_ID, workspace_id=OTHER_WORKSPACE_ID, name="Foreign Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"
_SYNC = f"{_BASE}/sync"


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=user_id, role=role)
        for role, user_id in USER_IDS.items()
    ]


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT, FOREIGN_AGENT], memberships=_memberships())
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _seed_url_source(repo: FakeKnowledgeRepository, title: str) -> uuid.UUID:
    return repo._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["seed"], source_type="url", title=title
    )


def _open_jobs(repo: FakeKnowledgeRepository, source_id: uuid.UUID) -> list[object]:
    return [j for j in repo._sources[source_id].jobs if j.status in ("queued", "running")]


def test_sync_is_registered_at_the_adr_0003_rule_4_path() -> None:
    """The path is pinned as a LITERAL against the generated OpenAPI
    document, not merely exercised through a client.

    Both halves matter, and the second is the one that was actually
    needed. This router was first mounted into `routes/v1.py`'s router
    with only the tail as its prefix; requests to the real URL worked,
    because the parent applied `/api/v1` on the way through — but the
    `APIRoute` object the repo's invariant suite enumerates carried the
    prefix-less path, so the route inventory named a path no client ever
    calls. Every client-driven test in this file passed throughout. Only
    a check against the registered path could see it."""
    app, _repo = _app_and_repo()
    paths = app.openapi()["paths"]

    expected = "/api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge/sync"
    assert expected in paths, f"{expected} is not registered; knowledge paths: " + str(
        sorted(p for p in paths if "knowledge" in p)
    )
    assert "post" in paths[expected]
    assert not [p for p in paths if p.endswith("/knowledge/sync") and p != expected], (
        "the sync endpoint is registered at more than one path: "
        + str([p for p in paths if p.endswith("/knowledge/sync")])
    )


def test_sync_requires_admin() -> None:
    """Every role in `ROLE_LEVELS`, not one of them. `admin` and `owner`
    are both admitted (`require_membership("admin")` is a floor, and
    `owner` sits above it); `viewer` and `editor` are both refused. The
    `editor` case is the load-bearing one — `knowledge.py`'s neighbouring
    mutating routes all gate on `editor`, so copying one of them without
    thinking produces exactly the implementation this assertion kills.

    The role list is derived from `ROLE_LEVELS` rather than written out,
    so a role added to `api/tenancy.py` later cannot silently go
    unexercised here."""
    app, repo = _app_and_repo()
    _seed_url_source(repo, "Docs")

    assert set(USER_IDS) == set(ROLE_LEVELS), (
        "this test must exercise every role api/tenancy.py defines; "
        f"missing {set(ROLE_LEVELS) - set(USER_IDS)}"
    )

    refused = {"viewer", "editor"}
    for role, user_id in USER_IDS.items():
        response = _client_for(app, user_id).post(_SYNC, json={})
        expected = 403 if role in refused else 202
        assert response.status_code == expected, f"role {role!r}: {response.status_code} {response.text}"

    # A non-member gets the tenancy 404, never a 403 that would confirm
    # the workspace is real.
    assert _client_for(app, NON_MEMBER_USER_ID).post(_SYNC, json={}).status_code == 404


def test_sync_enqueues_one_source_sync_per_enabled_url_source() -> None:
    """§15.6's fan-out. Two enabled URL sources are enqueued; a text
    source, a file source and a DISABLED url source are not — the last of
    the three is the one worth having, since `source_type` and
    `disabled_at` are two separate predicates and an implementation can
    honour one while dropping the other.

    `schedule_enabled` is deliberately NOT asserted here: it gates §15.7's
    nightly sweep, and an admin asking for a sync by hand must still get
    one on a source whose schedule is off. `_seed_source` leaves it at its
    column default of false, so these two sources prove that directly."""
    app, repo = _app_and_repo()
    url_a = _seed_url_source(repo, "Docs A")
    url_b = _seed_url_source(repo, "Docs B")
    text = repo._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["hello"], source_type="text", title="Text"
    )
    file_source = repo._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["hello"], source_type="file", title="File"
    )
    disabled = _seed_url_source(repo, "Retired")
    repo._sources[disabled].disabled_at = _NOW

    response = _client_for(app, USER_IDS["admin"]).post(_SYNC, json={})
    assert response.status_code == 202, response.text
    body = response.json()

    assert body["already_queued"] == []
    assert len(body["enqueued"]) == 2, body

    enqueued_job_ids = {uuid.UUID(job_id) for job_id in body["enqueued"]}
    for source_id in (url_a, url_b):
        jobs = repo._sources[source_id].jobs
        assert len(jobs) == 1, f"{source_id}: expected exactly one job, got {jobs}"
        assert jobs[0].kind == "source_sync"
        assert jobs[0].status == "queued"
        assert jobs[0].id in enqueued_job_ids

    for source_id in (text, file_source, disabled):
        assert repo._sources[source_id].jobs == [], f"{source_id} must not be enqueued for a crawl"

    # §15.6: `agent_sync` names a REQUEST, not a job. The fan-out is
    # direct, so NO `agent_sync` row is ever persisted — which is why the
    # worker's closed supported-kind set (.3's) contains `source_sync` and
    # not `agent_sync`. A row of that kind would be unclaimable by
    # construction and would sit `queued` forever, so its absence is the
    # assertion, not an implementation detail.
    every_kind = {j.kind for state in repo._sources.values() for j in state.jobs}
    assert "agent_sync" not in every_kind, f"an agent_sync row was persisted: kinds={every_kind}"
    assert every_kind == {"source_sync"}, every_kind


def test_sync_skips_a_source_that_already_has_a_queued_job() -> None:
    """The idempotent-enqueue rule. A source with an open job is reported
    in `already_queued` — by SOURCE id, not job id — and is not
    re-enqueued; §15.6 answers 202 here rather than 409, because the
    caller named no source, so §11's supersession rule (which is about a
    duplicate enqueue of one NAMED source) has no subject.

    Proved twice over: once with a pre-existing open job, and once by
    calling the route a second time, which must be a no-op. A second call
    that enqueued again would double every source's work on every retry a
    UI makes."""
    app, repo = _app_and_repo()
    busy = _seed_url_source(repo, "Busy")
    idle = _seed_url_source(repo, "Idle")
    # An open job on `busy`. Seeded as a `queued` row directly, because
    # "open" is a property of `status`, not of `kind`: `0008`'s partial
    # unique index is `(source_id) WHERE status IN ('queued','running')`
    # with no kind predicate, so an open `train` job blocks a
    # `source_sync` exactly as another `source_sync` would, and this
    # fixture must be able to say so.
    repo._sources[busy].jobs.append(
        IngestionJobRow(
            id=uuid.uuid4(), source_id=busy, source_version_id=None, status="queued",
            error=None, started_at=None, finished_at=None, created_at=_NOW,
            max_attempts=3, queue="default", kind="train", requested_by=USER_IDS["admin"],
        )
    )

    first = _client_for(app, USER_IDS["admin"]).post(_SYNC, json={})
    assert first.status_code == 202, first.text
    assert [uuid.UUID(s) for s in first.json()["already_queued"]] == [busy]
    assert len(first.json()["enqueued"]) == 1
    assert len(_open_jobs(repo, idle)) == 1

    second = _client_for(app, USER_IDS["admin"]).post(_SYNC, json={})
    assert second.status_code == 202, second.text
    assert second.json()["enqueued"] == []
    assert {uuid.UUID(s) for s in second.json()["already_queued"]} == {busy, idle}
    assert len(_open_jobs(repo, idle)) == 1, "a second call must not add a second open job"


def test_sync_is_audited_and_executes_no_job_inline() -> None:
    """Two assertions, and the invariant needs both.

    (1) The fan-out writes exactly one audit event, carrying the CALLING
    admin as actor — not the seeded system user, which is §11.1's actor
    for the scheduler's rows only (`test_seed.py` records why the two must
    not be collapsed).

    (2) The job is still `queued` after the response and the repository's
    stage-call log is empty: `POST .../sync` is enqueue-only, so no job
    transitioned state inside the request. Asserting only the audit row
    would pass an implementation that audited and then ran the crawl in
    the request thread."""
    app, repo = _app_and_repo()
    source_id = _seed_url_source(repo, "Docs")

    response = _client_for(app, USER_IDS["admin"]).post(_SYNC, json={})
    assert response.status_code == 202, response.text

    assert len(repo.audit_events) == 1, repo.audit_events
    event = repo.audit_events[0]
    assert event["actor_user_id"] == USER_IDS["admin"]
    assert isinstance(event["action"], str) and event["action"].endswith("sync_requested"), event

    jobs = repo._sources[source_id].jobs
    assert [j.status for j in jobs] == ["queued"]
    assert jobs[0].started_at is None and jobs[0].finished_at is None
    assert repo.calls == [], f"the route executed pipeline stages in-request: {repo.calls}"


def test_sync_on_a_foreign_agent_is_indistinguishable_from_absent() -> None:
    """The repo-wide identical-404 rule (`tests/invariants/
    test_route_indistinguishability.py`), asserted on THIS route with a
    real foreign agent rather than only through the invariant's generic
    sweep: `FOREIGN_AGENT` exists, in `OTHER_WORKSPACE_ID`, and a caller
    who is an admin of `WORKSPACE_ID` must not be able to tell it apart
    from a UUID that names nothing. Status AND body, since a differing
    message is an enumeration oracle just as much as a differing code."""
    app, repo = _app_and_repo()
    client = _client_for(app, USER_IDS["admin"])

    # Non-vacuity: without this, two 404s from a route that does not
    # exist at all would satisfy every assertion below.
    _seed_url_source(repo, "Docs")
    assert client.post(_SYNC, json={}).status_code == 202

    absent = uuid.uuid4()
    foreign_response = client.post(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{FOREIGN_AGENT_ID}/knowledge/sync", json={}
    )
    absent_response = client.post(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{absent}/knowledge/sync", json={}
    )

    assert foreign_response.status_code == 404, foreign_response.text
    assert foreign_response.status_code == absent_response.status_code
    # §5's flat envelope: {code, message, request_id}. The agent id is
    # masked out of both messages before comparison — echoing back the id
    # the caller themselves supplied leaks nothing, and is what every
    # other 404 in this codebase does.
    assert foreign_response.json()["code"] == absent_response.json()["code"]
    assert foreign_response.json()["message"].replace(
        str(FOREIGN_AGENT_ID), "<id>"
    ) == absent_response.json()["message"].replace(str(absent), "<id>")
