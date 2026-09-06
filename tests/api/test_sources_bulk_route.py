"""TASK-0016.3 — the bulk endpoint's HTTP surface (`docs/specs/
phase2-contracts.md` §16.5, plan §8.2):

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources:bulk

Eight claims, all offline against `_knowledge_fake_repository.
FakeKnowledgeRepository`.

The shape this file exists to defend: **a collection operation must not have
a scalar outcome.** Each of the natural collapses loses something the caller
needed, and each has its own test here —

  - one bad id `404`ing the whole call destroys the other ninety-nine
    results (`test_an_out_of_agent_id_is_not_found_and_does_not_fail_the_call`);
  - a per-id status that distinguished "exists in another agent" from
    "exists nowhere" would make this route an enumeration oracle across
    tenants (same test, second half);
  - one busy source `409`ing the whole call discards every other outcome
    (`test_bulk_train_skips_a_source_with_a_running_job`);
  - a set-based implementation returns rows in hash order and no test that
    only checks length would notice
    (`test_results_are_in_request_order_after_dedupe`).

The one boundary that IS a whole-call fact is tenancy: a non-member gets the
`404`, because returning a result list to them would confirm which ids exist
(`test_a_non_member_gets_the_same_404_as_an_unknown_workspace`).

**`SETTINGS` deliberately leaves `knowledge_job_execution` at its default,
`"inline"`** (`api/config.py:500`). That makes
`test_bulk_train_enqueues_and_executes_no_job_inline` a real test rather than
a tautology: the single-source train route DOES host the pipeline in-request
in this mode, so a bulk implementation that reused that handler's body
wholesale would run up to a hundred ingestion pipelines inside one request.
Bulk is enqueue-only unconditionally (INV-KNOW-0004, §16.5).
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
UNKNOWN_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000af")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b1")
OTHER_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b2")

USER_IDS = {
    "viewer": uuid.UUID("00000000-0000-0000-0000-0000000000c0"),
    "editor": uuid.UUID("00000000-0000-0000-0000-0000000000c1"),
    "admin": uuid.UUID("00000000-0000-0000-0000-0000000000c2"),
    "owner": uuid.UUID("00000000-0000-0000-0000-0000000000c3"),
}
# A member of a DIFFERENT workspace: authenticated, but a non-member here.
ELSEWHERE_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000c8")
# Authenticated and a member of nothing at all.
UNKNOWN_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000c9")

SETTINGS = Settings(session_secret="a" * 32)

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)
OTHER_AGENT = AgentRow(
    id=OTHER_AGENT_ID, workspace_id=WORKSPACE_ID, name="Other Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"
_BULK = f"{_BASE}/sources:bulk"


def _memberships() -> list[MembershipRow]:
    rows = [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=user_id, role=role)
        for role, user_id in USER_IDS.items()
    ]
    rows.append(
        MembershipRow(
            workspace_id=OTHER_WORKSPACE_ID, workspace_name="Elsewhere",
            user_id=ELSEWHERE_USER_ID, role="owner",
        )
    )
    return rows


def _app_and_repo(settings: Settings = SETTINGS) -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(agents=[DEMO_AGENT, OTHER_AGENT], memberships=_memberships())
    app = create_app(settings, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _client_for(app: FastAPI, user_id: uuid.UUID) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=user_id, email=f"{user_id}@acme.com", settings=SETTINGS, now=lambda: _NOW
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _seed(
    repo: FakeKnowledgeRepository,
    *,
    title: str,
    agent_id: uuid.UUID = AGENT_ID,
    active_index: int | None = 0,
    disabled: bool = False,
) -> uuid.UUID:
    source_id = repo._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=agent_id, contents=["body"],
        source_type="text", title=title, active_index=active_index,
    )
    if disabled:
        repo._sources[source_id].disabled_at = _NOW
    return source_id


def _open_job(
    repo: FakeKnowledgeRepository,
    source_id: uuid.UUID,
    *,
    status: str = "running",
    kind: str = "train",
) -> None:
    """An OPEN job on a source. Seeded as a row directly, because "open" is
    a property of `status`, not of `kind`: `0008`'s partial unique index is
    `(source_id) WHERE status IN ('queued','running')` with no kind
    predicate.

    `kind` matters for ONE case, and it is a real nuance of the machinery
    bulk reuses rather than a fixture convenience. §11.4's
    supersede-then-insert means an open **queued `train`** row is NOT a
    conflict — `create_ingestion_job` supersedes it and inserts a fresh
    one, so the source still ends up with exactly one open train job, which
    is precisely what the caller asked for. What genuinely conflicts is a
    `running` job of any kind, and an open job of a DIFFERENT kind
    (`source_sync`, `rescan`) at any open status. Those are the two cases
    §16.5's "skipped, not a 409" rule has to cover, and they are the two
    this fixture is used to build."""
    repo._sources[source_id].jobs.append(
        IngestionJobRow(
            id=uuid.uuid4(), source_id=source_id, source_version_id=None, status=status,
            error=None, started_at=None, finished_at=None, created_at=_NOW,
            max_attempts=3, queue="default", kind=kind, requested_by=USER_IDS["editor"],
        )
    )


def _statuses(payload: dict[str, object]) -> dict[uuid.UUID, str]:
    results = payload["results"]
    assert isinstance(results, list)
    return {uuid.UUID(str(row["id"])): str(row["status"]) for row in results}


def test_bulk_is_registered_at_the_contract_path() -> None:
    """The `:bulk` path segment, pinned as a LITERAL against the generated
    OpenAPI document.

    Two things are being checked and the second is the subtle one. A colon
    in a FastAPI path is legal, but `sources:bulk` sits directly beside
    `sources/{source_id}` — the paths must be registered distinctly, and a
    source whose id were somehow the literal text `bulk` must not be able
    to shadow this route. Registering the path as a literal and asserting
    it is present *and distinct from the `{source_id}` family* is the
    check; the client-driven tests below would all pass even if the router
    had swallowed one path into the other."""
    app, _repo = _app_and_repo()
    paths = app.openapi()["paths"]

    expected = "/api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge/sources:bulk"
    assert expected in paths, f"{expected} is not registered; knowledge paths: " + str(
        sorted(p for p in paths if "knowledge" in p)
    )
    assert "post" in paths[expected]
    assert expected not in {
        "/api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge/sources/{source_id}",
    }
    # The `{source_id}` family is still registered separately — the colon
    # route did not absorb or displace it.
    assert any(
        p.startswith("/api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge/sources/{source_id}")
        for p in paths
    ), sorted(p for p in paths if "knowledge" in p)


def test_bulk_requires_editor() -> None:
    """§16.5: editor+. Every role in `ROLE_LEVELS`, not one of them.

    Bulk opens no lower-privilege path to a state single-source disable
    already reaches at editor+ — what it adds is CARDINALITY. So `viewer`
    must be refused and `editor` must be admitted; gating this at admin+
    "because it is dangerous" would be a different (and unspecified)
    product, and gating it at viewer would hand read-only members a
    hundred-source disable."""
    app, repo = _app_and_repo()
    source_id = _seed(repo, title="Doc")

    assert set(USER_IDS) == set(ROLE_LEVELS), (
        "this test must exercise every role api/tenancy.py defines; "
        f"missing {set(ROLE_LEVELS) - set(USER_IDS)}"
    )

    for role, user_id in USER_IDS.items():
        response = _client_for(app, user_id).post(
            _BULK, json={"ids": [str(source_id)], "action": "enable"}
        )
        expected = 403 if role == "viewer" else 200
        assert response.status_code == expected, f"role {role!r}: {response.status_code} {response.text}"


def test_results_are_in_request_order_after_dedupe() -> None:
    """§16.5: one row per DISTINCT id, in REQUEST order, dedupe keeping the
    FIRST occurrence's position.

    Sent `[a, b, a, c]`, the answer is three rows in the order `a, b, c`. A
    set-based implementation returns them in hash order and a test that only
    checked the length would not notice. A duplicate that produced two rows
    would double-apply the action and double-count it in the UI's typed
    confirmation.

    Order is asserted against ids the fixture deliberately does NOT create
    in that order, so "request order" cannot be satisfied by accident by an
    implementation that returns creation order."""
    app, repo = _app_and_repo()
    a = _seed(repo, title="A")
    b = _seed(repo, title="B")
    c = _seed(repo, title="C")

    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK, json={"ids": [str(c), str(a), str(c), str(b)], "action": "disable"}
    )
    assert response.status_code == 200, response.text

    results = response.json()["results"]
    assert [uuid.UUID(row["id"]) for row in results] == [c, a, b], results
    assert len(results) == 3, "a duplicated id must produce ONE row, not two"
    assert [row["status"] for row in results] == ["disabled", "disabled", "disabled"]

    # And the duplicate really was applied once, not twice.
    assert len(repo.audit_events) == 3, repo.audit_events


def test_ids_above_one_hundred_or_empty_are_refused() -> None:
    """§16.5: `ids` is 1..100. Both bounds, and both as a `422` at
    `("body","ids")`.

    The 101-id case has a second assertion with real teeth: the request
    must be REFUSED, not silently truncated to the first hundred. A
    truncating implementation returns `200` and reports success over items
    it never touched, which is strictly worse than an error — the operator
    believes the other one did something."""
    app, repo = _app_and_repo()
    source_id = _seed(repo, title="Doc")
    client = _client_for(app, USER_IDS["editor"])

    empty = client.post(_BULK, json={"ids": [], "action": "disable"})
    assert empty.status_code == 422, empty.text

    too_many = client.post(
        _BULK, json={"ids": [str(uuid.uuid4()) for _ in range(101)], "action": "disable"}
    )
    assert too_many.status_code == 422, too_many.text

    for response in (empty, too_many):
        # §5's flat envelope: {code, message, details, request_id}. The
        # per-field locations live under `details.errors`, not under a
        # top-level FastAPI `detail` key — `api/errors.py`'s
        # `_handle_validation_error` reshapes them.
        assert response.json()["code"] == "validation_error", response.text
        locations = [tuple(d["loc"]) for d in response.json()["details"]["errors"]]
        assert any(loc[:2] == ("body", "ids") for loc in locations), (
            f"the 422 must point at ('body','ids'); got {locations}"
        )

    # Exactly 100 is legal — the bound is inclusive, and an off-by-one that
    # refused a full page would make the UI's own maximum selection
    # unusable.
    at_the_bound = client.post(
        _BULK,
        json={
            "ids": [str(source_id)] + [str(uuid.uuid4()) for _ in range(99)],
            "action": "disable",
        },
    )
    assert at_the_bound.status_code == 200, at_the_bound.text
    assert len(at_the_bound.json()["results"]) == 100


def test_an_out_of_agent_id_is_not_found_and_does_not_fail_the_call() -> None:
    """§16.5's per-id error channel, and the enumeration-oracle rule.

    Three assertions, and all three are needed:

    1. A foreign id (a real source under ANOTHER agent in the caller's own
       workspace) is `not_found` — not `403`, not a whole-call `404`.
    2. It is BYTE-IDENTICAL to the row a randomly generated, nonexistent id
       gets. Any difference — a distinct status, a `reason` present on one
       and not the other — lets a caller probe another agent's source ids
       by diffing responses.
    3. The good ids on either side of it were still applied. An
       implementation that raises on the first miss and unwinds is the
       defect; the bad id sits in the MIDDLE of the list precisely so a
       "stop at the first failure" implementation cannot pass by accident."""
    app, repo = _app_and_repo()
    first = _seed(repo, title="First")
    foreign = _seed(repo, title="Another agent's", agent_id=OTHER_AGENT_ID)
    last = _seed(repo, title="Last")
    absent = uuid.uuid4()

    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK, json={"ids": [str(first), str(foreign), str(last), str(absent)], "action": "disable"}
    )
    assert response.status_code == 200, (
        f"one bad id must not fail the call; got {response.status_code}: {response.text}"
    )

    rows = {uuid.UUID(row["id"]): row for row in response.json()["results"]}
    assert rows[first]["status"] == "disabled"
    assert rows[last]["status"] == "disabled"
    assert rows[foreign]["status"] == "not_found"
    assert rows[absent]["status"] == "not_found"

    foreign_row = dict(rows[foreign])
    absent_row = dict(rows[absent])
    foreign_row.pop("id")
    absent_row.pop("id")
    assert foreign_row == absent_row, (
        "the result row for another agent's source must be indistinguishable from the row for an "
        f"id that names nothing: {foreign_row!r} != {absent_row!r}"
    )

    assert repo._sources[first].disabled_at is not None
    assert repo._sources[last].disabled_at is not None
    assert repo._sources[foreign].disabled_at is None, "a foreign source must not be touched"


def test_a_non_member_gets_the_same_404_as_an_unknown_workspace() -> None:
    """I2 as a WHOLE-CALL fact, compared on BYTES.

    Unlike an item-level miss, tenancy cannot be reported per id: handing a
    non-member a result list would confirm which of the ids they guessed
    exist. So the whole call is a `404`, and it must be the SAME `404` an
    unknown workspace produces.

    The strict half is the first comparison, which follows
    `tests/invariants/test_route_indistinguishability.py:120` exactly —
    same URL, same pinned `X-Request-ID`, two different callers (one a
    member of another workspace, one a member of nothing), and
    `response.text` compared verbatim. A differing `detail`/`message`
    string is the leak, and only a byte comparison catches it.

    The second comparison covers the other axis — a real workspace the
    caller is not in, versus a workspace id that names nothing — where the
    two bodies legitimately echo back the different ids the caller
    themselves supplied, so those are masked before comparing."""
    app, repo = _app_and_repo()
    reachable = _seed(repo, title="Doc")
    body = {"ids": [str(uuid.uuid4())], "action": "disable"}
    headers = {"X-Request-ID": "invariant-i2-sources-bulk"}

    # Non-vacuity. Without this, a route that does not exist AT ALL answers
    # 404 to every caller and satisfies every assertion below — which is
    # exactly what this test did before the route was written.
    member_response = _client_for(app, USER_IDS["editor"]).post(
        _BULK, json={"ids": [str(reachable)], "action": "disable"}
    )
    assert member_response.status_code == 200, member_response.text

    elsewhere = _client_for(app, ELSEWHERE_USER_ID).post(_BULK, json=body, headers=headers)
    unknown_user = _client_for(app, UNKNOWN_USER_ID).post(_BULK, json=body, headers=headers)

    assert elsewhere.status_code == 404, elsewhere.text
    assert elsewhere.status_code == unknown_user.status_code
    assert elsewhere.text == unknown_user.text, (
        f"bodies differ: {elsewhere.text!r} (member elsewhere) != {unknown_user.text!r} (member of nothing)"
    )

    unknown_workspace = _client_for(app, ELSEWHERE_USER_ID).post(
        f"/api/v1/workspaces/{UNKNOWN_WORKSPACE_ID}/agents/{AGENT_ID}/knowledge/sources:bulk",
        json=body,
        headers=headers,
    )
    assert unknown_workspace.status_code == 404, unknown_workspace.text
    assert elsewhere.json()["code"] == unknown_workspace.json()["code"]
    assert elsewhere.json()["message"].replace(
        str(WORKSPACE_ID), "<id>"
    ) == unknown_workspace.json()["message"].replace(str(UNKNOWN_WORKSPACE_ID), "<id>")

    # And no result list reached them under any of the three.
    for response in (elsewhere, unknown_user, unknown_workspace):
        assert "results" not in response.json(), response.text


def test_bulk_train_enqueues_and_executes_no_job_inline() -> None:
    """INV-KNOW-0004 / §16.5: bulk `train` enqueues and runs NOTHING
    in-request.

    `SETTINGS` leaves `knowledge_job_execution` at its `"inline"` default
    (see this module's docstring), so the single-source train route WOULD
    host the pipeline here. That makes the two assertions below real:
    every job is still `queued` and never started, and the repository's
    stage-call log is empty. A hundred-source bulk train executed inline is
    a request that never returns."""
    app, repo = _app_and_repo()
    a = _seed(repo, title="A")
    b = _seed(repo, title="B")

    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK, json={"ids": [str(a), str(b)], "action": "train"}
    )
    assert response.status_code == 200, response.text

    rows = {uuid.UUID(row["id"]): row for row in response.json()["results"]}
    assert rows[a]["status"] == "queued" and rows[b]["status"] == "queued", rows
    assert rows[a]["job_id"] and rows[b]["job_id"], "a queued row carries the job id it created"
    assert rows[a]["job_id"] != rows[b]["job_id"]

    for source_id in (a, b):
        jobs = repo._sources[source_id].jobs
        assert [j.status for j in jobs] == ["queued"], jobs
        assert jobs[0].started_at is None and jobs[0].finished_at is None

    assert repo.calls == [], f"the route executed pipeline stages in-request: {repo.calls}"


def test_bulk_train_skips_a_source_with_a_running_job() -> None:
    """§16.5: a source with a queued or running job is `skipped` WITH a
    reason — never a `409` for the whole call.

    Collapsing a busy item into a status code discards every other outcome:
    here the call would report nothing about the source it did enqueue.

    Two genuinely-busy shapes are exercised, and `_open_job`'s docstring
    records why they are the right two: a `running` job, and an open job of
    a different KIND (a queued `source_sync`, i.e. a crawl the operator
    started or the nightly sweep enqueued). An open queued `train` row is
    deliberately NOT among them — §11.4's supersede-then-insert makes that
    one a supersession rather than a conflict, and the source still ends up
    with exactly one open train job. Reporting `queued` there is correct;
    "reuses the existing train machinery unchanged" (§16.5) means inheriting
    that rule, not overriding it inside a bulk loop.

    A DISABLED source is checked in the same call. The single-source train
    route `409`s on one (`SourceDisabledError`); in bulk the same fact is
    per-id, so it is `skipped` with a reason too — the per-id result IS the
    error channel, and the whole-call error shape is reserved for tenancy."""
    app, repo = _app_and_repo()
    running = _seed(repo, title="Running")
    syncing = _seed(repo, title="Syncing")
    disabled = _seed(repo, title="Disabled", disabled=True)
    idle = _seed(repo, title="Idle")
    _open_job(repo, running, status="running")
    _open_job(repo, syncing, status="queued", kind="source_sync")

    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK,
        json={"ids": [str(running), str(syncing), str(disabled), str(idle)], "action": "train"},
    )
    assert response.status_code == 200, (
        f"a busy source must not 409 the whole call; got {response.status_code}: {response.text}"
    )

    rows = {uuid.UUID(row["id"]): row for row in response.json()["results"]}
    for source_id, label in ((running, "running"), (syncing, "syncing"), (disabled, "disabled")):
        assert rows[source_id]["status"] == "skipped", (source_id, label, rows[source_id])
        assert rows[source_id].get("reason"), (
            f"a skipped row must carry a reason saying why ({label}): {rows[source_id]}"
        )
    assert rows[idle]["status"] == "queued", rows[idle]

    # The busy sources kept exactly the one open job they started with.
    for source_id in (running, syncing):
        assert len(repo._sources[source_id].jobs) == 1, repo._sources[source_id].jobs
    assert repo._sources[disabled].jobs == []


def test_every_bulk_action_writes_one_audit_event_per_affected_source() -> None:
    """§16.5: one audit event PER AFFECTED SOURCE, never one for the batch,
    and never one for a source whose result was `skipped` or `not_found`.

    `disable` and `enable` are asserted exactly: three affected sources, three
    events, each naming its own source, and zero events for the skipped and
    not-found rows in the same call. A single event for the batch makes "who
    disabled this source" unanswerable per source; an event for a source that
    was skipped records an action that never happened.

    `train` gets the same treatment, through `knowledge_source.train_requested`
    (orchestrator ruling, 2026-08-30). That event is written by
    `repository.enqueue_bulk_train` — a method added for THIS route, in the
    same transaction as the enqueue — and NOT by `create_ingestion_job`,
    which stays exactly as it is so the single-source train route's
    activation-time audit behaviour is untouched. `enqueue_agent_syncs` and
    its `knowledge_source.sync_requested` are the precedent for an
    enqueue-time audit written inside the repository transaction.

    The falsifier that shapes the assertions: an event written for a source
    whose result was `skipped` or `not_found` records an action that never
    happened. So every action is exercised with a skipped id AND an absent id
    in the same call, and the event count is asserted exactly, never as a
    lower bound.
    """
    app, repo = _app_and_repo()

    # --- disable: three affected, one skipped, one absent ---------------
    x, y, z = (_seed(repo, title=t) for t in ("X", "Y", "Z"))
    already_off = _seed(repo, title="Already off", disabled=True)
    absent = uuid.uuid4()

    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK,
        json={
            "ids": [str(x), str(y), str(already_off), str(z), str(absent)],
            "action": "disable",
            "reason": "retiring the old handbook",
        },
    )
    assert response.status_code == 200, response.text
    statuses = _statuses(response.json())
    assert statuses[already_off] == "skipped", statuses
    assert statuses[absent] == "not_found", statuses

    disable_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.disable"]
    assert [e["resource_id"] for e in disable_events] == [x, y, z], (
        "exactly one disable event per AFFECTED source, in order, and none for the skipped or "
        f"absent ids: {repo.audit_events}"
    )
    assert all(e["actor_user_id"] == USER_IDS["editor"] for e in disable_events)
    assert len(repo.audit_events) == 3, (
        f"no event may be written for a skipped or not_found row: {repo.audit_events}"
    )

    # --- enable: the same shape, in the other direction -----------------
    repo.audit_events.clear()
    still_on = _seed(repo, title="Still on")
    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK, json={"ids": [str(x), str(y), str(z), str(still_on), str(absent)], "action": "enable"}
    )
    assert response.status_code == 200, response.text
    statuses = _statuses(response.json())
    # Enable is idempotent: an already-enabled source is `enabled`, not
    # `skipped`, and it IS audited (§16.4) — so four affected here, not three.
    assert statuses[still_on] == "enabled", statuses
    assert statuses[absent] == "not_found", statuses

    enable_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.enable"]
    assert [e["resource_id"] for e in enable_events] == [x, y, z, still_on], repo.audit_events
    assert len(repo.audit_events) == 4, (
        f"no event may be written for the not_found row: {repo.audit_events}"
    )

    # --- train: one knowledge_source.train_requested per QUEUED source --
    # Three affected, one busy (skipped), one absent (not_found), in a
    # single call — so "no event for a skipped or not_found row" is proved
    # in the same breath as "one event for each source that really was
    # enqueued", rather than in a separate call where a batch-level event
    # would still look right.
    repo.audit_events.clear()
    p, q, r = (_seed(repo, title=t) for t in ("P", "Q", "R"))
    busy = _seed(repo, title="Busy")
    _open_job(repo, busy, status="running")

    response = _client_for(app, USER_IDS["editor"]).post(
        _BULK,
        json={
            "ids": [str(p), str(busy), str(q), str(absent), str(r)],
            "action": "train",
            "reason": "quarterly refresh",
        },
    )
    assert response.status_code == 200, response.text
    statuses = _statuses(response.json())
    assert [statuses[i] for i in (p, q, r)] == ["queued", "queued", "queued"], statuses
    assert statuses[busy] == "skipped", statuses
    assert statuses[absent] == "not_found", statuses

    train_events = [e for e in repo.audit_events if e["action"] == "knowledge_source.train_requested"]
    assert [e["resource_id"] for e in train_events] == [p, q, r], (
        "exactly one knowledge_source.train_requested per QUEUED source, in order, and none for "
        f"the busy or absent ids: {repo.audit_events}"
    )
    assert all(e["actor_user_id"] == USER_IDS["editor"] for e in train_events)
    assert len(repo.audit_events) == 3, (
        f"no event may be written for a skipped or not_found row: {repo.audit_events}"
    )

    # The single-source train route is UNCHANGED by this: it still writes
    # nothing at enqueue and audits at activation (its entry in
    # test_mutating_routes_audited's _KNOWN_UNAUDITED_BY_DESIGN says so).
    # Asserted here because the tempting way to give bulk its event —
    # adding one to create_ingestion_job — would silently change that
    # route too, and no test of THIS file would notice.
    single_app, single_repo = _app_and_repo(
        Settings(session_secret="a" * 32, knowledge_job_execution="worker")
    )
    single_source = _seed(single_repo, title="Trainable")
    single_response = _client_for(single_app, USER_IDS["editor"]).post(
        f"{_BASE}/sources/{single_source}/train", json={}
    )
    assert single_response.status_code == 202, single_response.text
    assert single_repo.audit_events == [], (
        "the single-source train route must keep auditing at activation, not at enqueue: "
        f"{single_repo.audit_events}"
    )
