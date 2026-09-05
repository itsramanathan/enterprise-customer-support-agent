"""TASK-0016.3 — the re-enable endpoint's HTTP surface (`docs/specs/
phase2-contracts.md` §16.4, plan §8.2):

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/{sid}/enable

Five claims, all offline against `_knowledge_fake_repository.
FakeKnowledgeRepository`. Every one is a decision the ROUTE makes — who may
call it, what it answers, whether it audits, whether a retry is safe, and
whether it leaks the existence of another tenant's source — and none of them
is a database fact.

The load-bearing one is
`test_enable_clears_disabled_at_and_leaves_active_version_null`. Disable is a
tombstone that does NOT touch `active_version_id` (`api/repository.py`'s
`disable_source`: the UPDATE sets `disabled_at` and `updated_at`, nothing
else), so a re-enabled source's old pointer is still sitting in the column
and "restoring" it is a one-line change that looks helpful. It would put a
source nobody re-approved back into the answering set — EXP-0010's class, and
the highest-severity defect available in this subtask. §16.4 therefore states
the rule as *leaves `active_version_id` alone*, and the test asserts the
observable consequence: the returned source has no active version and the
`status` the API reports is not a serving one.

`test_enable_requires_editor` exercises EVERY role in `api/tenancy.py`'s
`ROLE_LEVELS`, not just `viewer`: a test that only checked `viewer` would
pass an implementation gated on `require_membership("admin")`, which — since
the neighbouring agent-wide sync route IS admin+ — is the single most likely
way to get this route's authz wrong.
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
from enterprise_support_agent.api.tenancy import ROLE_LEVELS, get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

_NOW = datetime(2026, 8, 30, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b1")
OTHER_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b2")

USER_IDS = {
    "viewer": uuid.UUID("00000000-0000-0000-0000-0000000000c0"),
    "editor": uuid.UUID("00000000-0000-0000-0000-0000000000c1"),
    "admin": uuid.UUID("00000000-0000-0000-0000-0000000000c2"),
    "owner": uuid.UUID("00000000-0000-0000-0000-0000000000c3"),
}

SETTINGS = Settings(session_secret="a" * 32)

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)
# A SECOND agent in the SAME workspace the caller is a member of. This is
# what makes the indistinguishability test below non-vacuous: the caller
# can reach this agent, so a source under it is refused because of the
# `agent_id` scope on the lookup, not because of the tenancy gate — which
# is exactly the path an implementation forgets to scope.
OTHER_AGENT = AgentRow(
    id=OTHER_AGENT_ID, workspace_id=WORKSPACE_ID, name="Other Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"


def _enable_path(source_id: uuid.UUID) -> str:
    return f"{_BASE}/sources/{source_id}/enable"


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=user_id, role=role)
        for role, user_id in USER_IDS.items()
    ]


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT, OTHER_AGENT], memberships=_memberships())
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


def _seed_disabled_source(
    repo: FakeKnowledgeRepository,
    *,
    agent_id: uuid.UUID = AGENT_ID,
    title: str = "Retired handbook",
    active_index: int | None = 0,
) -> uuid.UUID:
    """A source that was trained (so it has a real `active_version_id` in
    the column) and then disabled. `active_index=0` is the point: the
    pointer is NOT null going in, so a test asserting it is null coming out
    is proving the route left it alone rather than observing a column that
    was empty all along."""
    source_id = repo._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=agent_id, contents=["handbook v1"],
        source_type="text", title=title, active_index=active_index,
    )
    repo._sources[source_id].disabled_at = _NOW
    return source_id


def test_enable_is_registered_at_the_contract_path() -> None:
    """The path is pinned as a LITERAL against the generated OpenAPI
    document, not merely exercised through a client.

    `knowledge_sync.py`'s own `test_sync_is_registered_at_the_adr_0003_rule_4_path`
    records why: that router was first mounted into `routes/v1.py`'s router
    with only the tail as its prefix, requests to the real URL worked
    (the parent applied `/api/v1` on the way through), but the `APIRoute`
    object the invariant suite enumerates carried a prefix-less path no
    client ever calls. Every client-driven test still passed. Only a check
    against the REGISTERED path can see that."""
    app, _repo = _app_and_repo()
    paths = app.openapi()["paths"]

    expected = (
        "/api/v1/workspaces/{workspace_id}/agents/{agent_id}"
        "/knowledge/sources/{source_id}/enable"
    )
    assert expected in paths, f"{expected} is not registered; knowledge paths: " + str(
        sorted(p for p in paths if "knowledge" in p)
    )
    assert "post" in paths[expected]


def test_enable_requires_editor() -> None:
    """§16.4: editor+. Every role in `ROLE_LEVELS`, not one of them —
    `viewer` refused, `editor`/`admin`/`owner` admitted. The `admin` case is
    the load-bearing one in the OTHER direction: the neighbouring
    agent-wide sync route IS admin+, so copying it produces an
    implementation that refuses the editor who is supposed to be the
    primary caller here.

    The role list is derived from `ROLE_LEVELS` rather than written out, so
    a role added to `api/tenancy.py` later cannot silently go
    unexercised."""
    app, repo = _app_and_repo()

    assert set(USER_IDS) == set(ROLE_LEVELS), (
        "this test must exercise every role api/tenancy.py defines; "
        f"missing {set(ROLE_LEVELS) - set(USER_IDS)}"
    )

    for role, user_id in USER_IDS.items():
        # A fresh disabled source per role: enable is idempotent, but a
        # shared fixture would let a passing earlier role mask a later one.
        source_id = _seed_disabled_source(repo, title=f"Doc for {role}")
        response = _client_for(app, user_id).post(_enable_path(source_id), json={})
        expected = 403 if role == "viewer" else 200
        assert response.status_code == expected, f"role {role!r}: {response.status_code} {response.text}"


def test_enable_clears_disabled_at_and_leaves_active_version_null() -> None:
    """§16.4's central rule, asserted on both sides of the boundary.

    Going in, the source is disabled AND its `active_version_id` column
    holds a real version id (`active_index=0`). Coming out:

      - `disabled_at` is null — the flip actually happened;
      - the serialized source's `active_version` is null and its `status`
        is not a serving one — the pointer was NOT restored, inferred or
        back-filled.

    An implementation that "helpfully" re-points `active_version_id` at the
    latest version would satisfy the first assertion and fail the second,
    and would put a source nobody re-approved back into the answering set
    (EXP-0010)."""
    app, repo = _app_and_repo()
    source_id = _seed_disabled_source(repo)
    version_id_before = repo._sources[source_id].active_version_id
    assert version_id_before is not None, "fixture must start with a NON-null pointer or this proves nothing"

    response = _client_for(app, USER_IDS["editor"]).post(_enable_path(source_id), json={})
    assert response.status_code == 200, response.text

    source = response.json()["source"]
    assert source["disabled_at"] is None, source
    assert source["active_version"] is None, (
        "a re-enabled source must come back with NO active version — it has to be trained "
        f"again (§16.4). Got: {source['active_version']!r}"
    )
    assert source["status"] != "active", (
        f"a re-enabled source must not be presented as serving; status was {source['status']!r}"
    )

    # And the same fact read back off the store, not only off the response
    # body: a route that answered correctly while leaving the column set
    # would still be serving that version to the retrieval path.
    assert repo._sources[source_id].disabled_at is None
    assert repo._sources[source_id].active_version_id is None, (
        "the stored serving pointer must be cleared or left null — never restored"
    )


def test_enable_is_audited() -> None:
    """§16.4: audited, `knowledge_source.enable`, actor = the CALLING user.

    The action string is asserted as a suffix rather than exactly, for the
    same reason `test_knowledge_sync_route.py` does it: the audit vocabulary
    lives at each `write_audit_event(...)` call site (there is no enum in
    the schema — `audit_events.action` is `TEXT NOT NULL`), so this test
    pins the name it was specified with without pretending to be the
    registry."""
    app, repo = _app_and_repo()
    source_id = _seed_disabled_source(repo)

    response = _client_for(app, USER_IDS["editor"]).post(
        _enable_path(source_id), json={"reason": "back in service"}
    )
    assert response.status_code == 200, response.text

    assert len(repo.audit_events) == 1, repo.audit_events
    event = repo.audit_events[0]
    assert event["action"] == "knowledge_source.enable", event
    assert event["resource_type"] == "knowledge_source"
    assert event["resource_id"] == source_id
    assert event["actor_user_id"] == USER_IDS["editor"], (
        "the actor is the calling editor, never a system identity"
    )


def test_enable_is_idempotent() -> None:
    """§16.4: enabling an already-enabled source is a no-op that STILL
    returns the row and STILL audits.

    Both halves are failure modes with teeth. A second call that `409`s
    makes a retry after a dropped response look like a failure and teaches
    the UI to show an error for a state the caller already has. A second
    call that succeeds silently WITHOUT auditing loses the record that
    someone acted — and "who re-enabled this source" becomes unanswerable
    precisely in the case where it was done twice.

    **The third half, added after `.2` caught the gap.** Re-enabling twice is
    not the only idempotent path, and it is the easy one: after the first
    enable the pointer is already null, so a second call cannot be observed
    clearing anything. The case with teeth is enabling a source that was
    NEVER disabled and IS currently serving. "No-op" has to mean no-op there
    too — an implementation that clears `active_version_id` unconditionally
    takes a live, working source OFFLINE, which is the mirror image of the
    defect the disable-then-enable assertions catch: an availability failure
    instead of a stale-serving one. Without this fixture the rest of this
    test passes against exactly that implementation, which is the vacuous
    pass `.2` identified.

    The two halves together pin the CONDITIONAL shape: clear the pointer
    when the source really was disabled, touch nothing when it was not, and
    audit either way."""
    app, repo = _app_and_repo()
    source_id = _seed_disabled_source(repo)
    client = _client_for(app, USER_IDS["editor"])

    first = client.post(_enable_path(source_id), json={})
    assert first.status_code == 200, first.text

    second = client.post(_enable_path(source_id), json={})
    assert second.status_code == 200, (
        f"a second enable must not fail — retry has to be safe. Got {second.status_code}: {second.text}"
    )
    assert second.json()["source"]["disabled_at"] is None
    assert second.json()["source"]["active_version"] is None

    assert len(repo.audit_events) == 2, (
        f"the idempotent second enable must still be audited; events: {repo.audit_events}"
    )
    assert [e["action"] for e in repo.audit_events] == [
        "knowledge_source.enable",
        "knowledge_source.enable",
    ]

    # The half that was missing: a source that was NEVER disabled and is
    # SERVING right now. Enabling it must change nothing about what it
    # serves, and must still audit.
    serving = repo._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["live handbook"],
        source_type="text", title="Never disabled", active_index=0,
    )
    pointer_before = repo._sources[serving].active_version_id
    assert pointer_before is not None and repo._sources[serving].disabled_at is None, (
        "fixture must be a SERVING, never-disabled source or this proves nothing"
    )

    response = client.post(_enable_path(serving), json={})
    assert response.status_code == 200, response.text
    assert response.json()["source"]["disabled_at"] is None
    assert response.json()["source"]["active_version"] is not None, (
        "enabling an already-enabled source must not take it offline — it is a no-op, and a "
        "live source has to keep serving what it was serving"
    )
    assert response.json()["source"]["status"] == "active", (
        "a serving source must still report status 'active' after a no-op enable; got "
        f"{response.json()['source']['status']!r}"
    )
    assert repo._sources[serving].active_version_id == pointer_before, (
        "the serving pointer of a never-disabled source must be UNTOUCHED by an enable; "
        f"was {pointer_before}, now {repo._sources[serving].active_version_id}"
    )
    assert [e["resource_id"] for e in repo.audit_events][-1] == serving, (
        f"the no-op enable must still be audited: {repo.audit_events}"
    )
    assert repo.audit_events[-1]["action"] == "knowledge_source.enable"


def test_enable_on_a_foreign_source_is_indistinguishable_from_absent() -> None:
    """I2, applied to this route with a REAL foreign source rather than
    only through the invariant suite's generic sweep.

    `OTHER_AGENT` is in the caller's OWN workspace, so the tenancy gate
    admits them; the source under it is out of reach only because the
    lookup is scoped by `agent_id`. That is the interesting case — a
    handler that scopes by workspace alone would enable another agent's
    source, and a handler that scopes correctly but reports the miss
    differently from a nonexistent id would turn this route into an
    existence oracle for other agents' source ids.

    Status AND body are compared, with the caller-supplied id masked out of
    both (echoing back an id the caller themselves sent leaks nothing, and
    is what every other 404 in this codebase does)."""
    app, repo = _app_and_repo()
    client = _client_for(app, USER_IDS["editor"])

    # Non-vacuity: without a source this caller CAN enable, two 404s from a
    # route that does not exist at all would satisfy every assertion below.
    reachable = _seed_disabled_source(repo, title="Reachable")
    assert client.post(_enable_path(reachable), json={}).status_code == 200

    foreign = _seed_disabled_source(repo, agent_id=OTHER_AGENT_ID, title="Another agent's")
    absent = uuid.uuid4()

    foreign_response = client.post(_enable_path(foreign), json={})
    absent_response = client.post(_enable_path(absent), json={})

    assert foreign_response.status_code == 404, foreign_response.text
    assert foreign_response.status_code == absent_response.status_code
    assert foreign_response.json()["code"] == absent_response.json()["code"]
    assert foreign_response.json()["message"].replace(
        str(foreign), "<id>"
    ) == absent_response.json()["message"].replace(str(absent), "<id>"), (
        "the 404 for another agent's source must be byte-identical (modulo the caller's own id) "
        "to the 404 for an id that names nothing"
    )

    # And nothing happened to the foreign source.
    assert repo._sources[foreign].disabled_at is not None, "a refused enable must not mutate the row"
