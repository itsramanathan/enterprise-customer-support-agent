"""RED first: `GET /workspaces/{ws}/agents` returns every row, unbounded.

At HEAD the route calls `list_agents(workspace_id)` and serializes whatever
comes back (`api/routes/v1.py`, `api/repository.py`'s
`_AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 ORDER BY a.created_at"` --
no LIMIT anywhere). A workspace that has accumulated agents therefore ships
its entire table in one response and the page built on it becomes unusable;
this is what actually broke six of ten browser specs during the Phase 2
handoff (docs/phase2-plan.md addendum B).

The contract this pins is ADDITIVE, which is the whole reason it is legal
against the frozen surface in docs/specs/phase1-contracts.md §6:

  - no query params  -> byte-identical to today's `{"agents": [...]}`,
                        every row, so existing callers cannot notice.
  - ?limit=&offset=  -> bounded window, plus an additive `total` for the
                        page-count UI.

A fake repository stands in for Postgres so this runs offline, matching
`test_agents_routes.py`. The fake below implements the POST-fix
`list_agents(workspace_id, *, limit, offset)` signature deliberately: that
way these tests fail because the ROUTE ignores the query parameters, not
because a fake choked on an argument it had never seen. A RED test must
fail for the reason it is about to be fixed by.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow

SETTINGS = Settings(session_secret="a" * 32)
CALLER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000cc")
WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")

_NOW = datetime(2026, 8, 26, tzinfo=timezone.utc)
TOTAL_AGENTS = 30

# The server-side ceiling on `limit`, read from the route rather than
# duplicated, so this test cannot drift from the value actually enforced — a
# hardcoded copy would keep passing after someone changed the route.
# Fetched with getattr rather than a plain import ON PURPOSE: while the route
# has no ceiling, a plain import is a COLLECTION error, which takes this whole
# file down instead of failing one test. A red test must fail inside a test
# body.
def _max_page_size() -> int | None:
    from enterprise_support_agent.api.routes import v1

    return getattr(v1, "MAX_PAGE_SIZE", None)


def _agents(count: int) -> list[AgentRow]:
    """`count` agents in a stable created_at order, so a window assertion
    names exactly which rows it expects rather than a set."""
    return [
        AgentRow(
            id=uuid.UUID(int=index + 1),
            workspace_id=WORKSPACE_ID,
            name=f"Agent {index:02d}",
            status="draft",
            created_at=_NOW + timedelta(minutes=index),
            updated_at=_NOW + timedelta(minutes=index),
        )
        for index in range(count)
    ]


class _FakeRepository:
    def __init__(self, agents: list[AgentRow]) -> None:
        self._agents = agents

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return workspace_id == WORKSPACE_ID

    async def list_agents(
        self,
        workspace_id: uuid.UUID,
        *,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[AgentRow]:
        rows = [agent for agent in self._agents if agent.workspace_id == workspace_id]
        if limit is None and offset is None:
            # `offset is None`, not `not offset` — the fake carried the same
            # falsy-zero bug as the real repository, so these tests certified
            # the defect instead of catching it. A fake that mirrors the
            # implementation's mistake is worse than no fake.
            # Unpaginated: oldest-first, the order this route always had.
            rows.sort(key=lambda agent: (agent.created_at, agent.id))
            return rows
        # Paginated: newest-first, so page 1 holds the most recently created
        # agents (DEC-0005-F). The fake mirrors the real statements in
        # api/repository.py; if it did not, these tests would certify an
        # ordering the database does not actually produce.
        rows.sort(key=lambda agent: (agent.created_at, agent.id), reverse=True)
        start = offset or 0
        return rows[start : start + limit] if limit is not None else rows[start:]

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        return len([a for a in self._agents if a.workspace_id == workspace_id])

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        if user_id == CALLER_USER_ID and workspace_id == WORKSPACE_ID:
            return MembershipRow(
                workspace_id=workspace_id, workspace_name="Demo", user_id=user_id, role="owner"
            )
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        if user_id != CALLER_USER_ID:
            return []
        return [
            MembershipRow(
                workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=user_id, role="owner"
            )
        ]


def _client(repository: _FakeRepository) -> TestClient:
    from enterprise_support_agent.api.routes.v1 import get_repository

    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository] = lambda: repository
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=CALLER_USER_ID, email="caller@acme.com", settings=SETTINGS, now=lambda: _NOW
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def test_limit_bounds_the_number_of_agents_returned() -> None:
    """The defect itself: 30 agents exist, the caller asks for 10, and today
    all 30 come back because the route has no limit parameter to honor."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10")

    assert response.status_code == 200
    assert len(response.json()["agents"]) == 10


def test_the_first_page_holds_the_most_recently_created_agents() -> None:
    """DEC-0005-F. Oldest-first plus a window hides a just-created agent on the
    last page, which is invisible from the page the dashboard lands on — the
    regression pagination introduced and the browser suite caught. Page 1 must
    be the newest agents, so "the newest agent is reachable" holds by
    construction rather than by luck."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=5")

    assert response.status_code == 200
    names = [agent["name"] for agent in response.json()["agents"]]
    assert names == [f"Agent {index:02d}" for index in range(29, 24, -1)]


def test_the_unpaginated_path_keeps_its_original_oldest_first_order() -> None:
    """The other half of the asymmetry, and the reason it is legal: a caller
    that sends no parameters still gets the exact order it always got. If this
    ever fails, §6.1's byte-identical promise is broken."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents")

    assert response.status_code == 200
    names = [agent["name"] for agent in response.json()["agents"]]
    assert names == [f"Agent {index:02d}" for index in range(TOTAL_AGENTS)]


def test_offset_selects_the_next_window_in_created_at_order() -> None:
    """Paging is only useful if the second page is the rows the first page
    did not show. Names are asserted, not just the count, so an off-by-one
    window (or an ignored offset that re-serves page one) fails here."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10&offset=10")

    assert response.status_code == 200
    names = [agent["name"] for agent in response.json()["agents"]]
    # Newest-first: page 1 is Agent 29..20, so page 2 is Agent 19..10.
    assert names == [f"Agent {index:02d}" for index in range(19, 9, -1)]


def test_total_reports_the_full_count_not_the_page_size() -> None:
    """`total` is what lets the UI say "page 1 of 3" and what makes the
    difference between "no more agents" and "no more agents on this page"
    visible at all."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10")

    assert response.status_code == 200
    assert response.json()["total"] == TOTAL_AGENTS


def test_a_final_partial_page_is_returned_without_padding() -> None:
    """offset=25 with limit=10 leaves 5 rows. A window implementation that
    clamps or pads would show phantom agents."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10&offset=25")

    assert response.status_code == 200
    body = response.json()
    # Newest-first: the tail of the ordering is the OLDEST five agents.
    assert [agent["name"] for agent in body["agents"]] == [
        f"Agent {index:02d}" for index in range(4, -1, -1)
    ]
    assert body["total"] == TOTAL_AGENTS


def test_an_offset_past_the_end_is_an_empty_page_not_an_error() -> None:
    """Racing a deletion past the last page is an ordinary thing for a UI to
    do; it must not 404 or 500."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10&offset=999")

    assert response.status_code == 200
    assert response.json()["agents"] == []


def test_omitting_the_parameters_preserves_the_frozen_unpaginated_contract() -> None:
    """The additive half of the contract, and the reason this change is legal
    against docs/specs/phase1-contracts.md §6: a caller that sends no
    pagination parameters — every client that exists at HEAD — gets exactly
    what it got before. This one passes at HEAD; it is the regression guard
    for the fix, not part of the RED."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents")

    assert response.status_code == 200
    assert len(response.json()["agents"]) == TOTAL_AGENTS


def test_a_nonsense_limit_is_rejected_rather_than_silently_ignored() -> None:
    """A limit the server quietly drops is how an unbounded response comes
    back through the front door — the exact failure mode being fixed. 422 is
    the envelope's validation status (phase1-contracts §6)."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    for bad in ("0", "-1", "abc"):
        response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit={bad}")
        assert response.status_code == 422, f"limit={bad} was not rejected"


def test_an_unbounded_limit_is_rejected_rather_than_honored() -> None:
    """The ceiling the first pass missed.

    Rejecting `limit=0` closes the front door, but nothing stopped
    `?limit=1000000`, which re-opens the exact defect this contract exists to
    close: one request pulls the whole table and the response is unbounded
    again. A caller cannot be trusted to choose a sane page size — the server
    owns the ceiling, or there is no ceiling.

    422 rather than a silent clamp, matching how a nonsense `limit` is
    handled: a caller that asked for 1,000,000 rows and received 200 with no
    indication is being lied to, and will page incorrectly on the assumption
    it holds everything.
    """
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=1000000")

    assert response.status_code == 422, (
        "an arbitrarily large limit was accepted — the response is unbounded again, which is "
        "the defect this whole contract exists to close"
    )
    body = response.json()
    # The envelope is `{code, message, request_id, details?}` — `details` is an
    # optional documented member (api/errors.py, tests/api/test_errors.py), and
    # a validation failure is exactly the case that populates it. Assert the
    # required members and the code, not an exact key set that would forbid the
    # optional one.
    assert {"code", "message", "request_id"} <= set(body.keys())
    assert body["code"] == "validation_error"


def test_the_maximum_allowed_limit_is_itself_accepted() -> None:
    """The boundary is inclusive and usable: whatever ceiling the route
    enforces must be a value a client can actually request, or the documented
    maximum is a lie."""
    maximum = _max_page_size()
    assert maximum is not None, (
        "api/routes/v1.py defines no MAX_PAGE_SIZE, so there is no server-owned ceiling on "
        "`limit` at all and the response is unbounded on request."
    )
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit={maximum}")

    assert response.status_code == 200
    assert response.json()["total"] == TOTAL_AGENTS


def test_offset_without_limit_is_rejected_rather_than_returning_everything() -> None:
    """The hole MAX_PAGE_SIZE did not close, found in review.

    `le=MAX_PAGE_SIZE` constrains `limit` — but it never fires when `limit` is
    ABSENT. An `?offset=N` request has no limit to constrain, so the window
    degenerates to "everything from N to the end" while the response still
    carries a `total` key and therefore still looks paginated to its caller.
    Verified against the live API before this test was written: `?offset=5`
    against 59 agents returned 54 rows with `total: 59`.

    That is precisely what DEC-0005-B rules out — the server owns the ceiling,
    or there is no ceiling. 422 rather than quietly applying a default, for the
    same reason an over-large limit is rejected rather than clamped: a caller
    that receives a bounded page it never asked to be bounded has no way to
    know it is holding a fragment.
    """
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?offset=5")

    assert response.status_code == 422, (
        "offset without limit returned an unbounded window — the response carries `total` and "
        "looks paginated, but contains every remaining row"
    )
    assert response.json()["code"] == "validation_error"


def test_offset_zero_without_limit_is_also_rejected() -> None:
    """`offset=0` is the sharper case, because `0` is falsy: any
    `limit is None and not offset` style branch treats it as "no pagination
    requested" and serves the whole table. Live check before the fix:
    `?offset=0` returned all 59 rows."""
    client = _client(_FakeRepository(_agents(TOTAL_AGENTS)))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?offset=0")

    assert response.status_code == 422
