"""Fix 13 (docs/harness-fixes/13-task-0005-proofs.md): TASK-0005.risk.yaml's
agents-list-pagination surface has one `kind: interleaving` claim with no
proof — "list page N (offset-based) || concurrent agent creation" —
whose `concurrency.accepted_race` explicitly accepts offset drift
("total and the returned page can disagree by the number of rows
inserted between the two queries") but still requires: no crash, no
silent double-count, no UNBOUNDED divergence.

`kind: interleaving` cannot resolve to a Playwright proof — fix 13's own
design doc flags this explicitly: e2e/tests/agents-pagination.spec.ts's
"paging through the list reaches every agent" spec exercises concurrent
OTHER test workers, which is real interleaving, but `risk.py`'s
`kind_matches_proof` requires a `browser`-kind proof to declare
`kind: e2e`/`browser` — `interleaving` would mismatch. This is a pytest
proof instead: the offline fake repository, mutated BETWEEN two page
reads exactly the way a concurrent insert would land between two live
queries, is the correct instrument for a deterministic reproduction of an
inherently racy behaviour — a live-Postgres version of this test would be
flaky by construction (the race window is not controllable), which is
its own defect class this avoids on purpose.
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
_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)


def _agents(count: int) -> list[AgentRow]:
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


class _MutableRepository:
    """Same pagination semantics as test_agents_pagination.py's fake, but
    exposes `insert(agent)` so a test can mutate the backing list BETWEEN
    two requests through the SAME TestClient — the deterministic
    equivalent of "a concurrent worker inserts a row between two page
    fetches"."""

    def __init__(self, agents: list[AgentRow]) -> None:
        self._agents = list(agents)

    def insert(self, agent: AgentRow) -> None:
        self._agents.append(agent)

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return workspace_id == WORKSPACE_ID

    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]:
        rows = [a for a in self._agents if a.workspace_id == workspace_id]
        if limit is None and offset is None:
            rows.sort(key=lambda a: (a.created_at, a.id))
            return rows
        rows.sort(key=lambda a: (a.created_at, a.id), reverse=True)
        start = offset or 0
        return rows[start : start + limit] if limit is not None else rows[start:]

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        return len([a for a in self._agents if a.workspace_id == workspace_id])

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        if user_id == CALLER_USER_ID and workspace_id == WORKSPACE_ID:
            return MembershipRow(workspace_id=workspace_id, workspace_name="Demo", user_id=user_id, role="owner")
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        if user_id != CALLER_USER_ID:
            return []
        return [MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=user_id, role="owner")]


def _client(repository: _MutableRepository) -> TestClient:
    from enterprise_support_agent.api.routes.v1 import get_repository

    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository] = lambda: repository
    client = TestClient(app)
    cookie = auth.issue_session(user_id=CALLER_USER_ID, email="caller@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def test_a_concurrent_insert_between_two_page_fetches_only_exhibits_the_accepted_offset_drift() -> None:
    """30 agents, page size 10. Fetch page 1, insert a brand-new (newest)
    agent between the two reads, fetch page 2. Newest-first ordering means
    the insert lands at the very top and shifts every existing row one
    slot later — so page 2's window now starts one row earlier than it did
    for page 1's read, and the row that was LAST on page 1 reappears FIRST
    on page 2. That is exactly the accepted drift
    (`concurrency.accepted_race`, TASK-0005.risk.yaml): a duplicate, never
    a crash, never a skip, never an unbounded divergence between `total`
    and the returned page.
    """
    repository = _MutableRepository(_agents(30))
    client = _client(repository)

    page1 = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10&offset=0")
    assert page1.status_code == 200
    page1_body = page1.json()
    page1_ids = [a["name"] for a in page1_body["agents"]]
    total_before = page1_body["total"]

    # The interleaving: a concurrent worker's insert lands between the two
    # reads, mirroring "list page N (offset-based) || concurrent agent
    # creation" from TASK-0005.risk.yaml's concurrency.interleavings.
    repository.insert(
        AgentRow(
            id=uuid.UUID(int=999),
            workspace_id=WORKSPACE_ID,
            name="Agent NEW",
            status="draft",
            created_at=_NOW + timedelta(minutes=999),  # newest
            updated_at=_NOW + timedelta(minutes=999),
        )
    )

    page2 = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10&offset=10")
    assert page2.status_code == 200, "a concurrent insert between two page reads must never crash the second read"
    page2_body = page2.json()
    page2_ids = [a["name"] for a in page2_body["agents"]]
    total_after = page2_body["total"]

    # No unbounded divergence: total moved by exactly the one inserted row,
    # not by an amount the request itself cannot explain.
    assert total_after - total_before == 1, (
        f"total diverged by {total_after - total_before}, not the single row inserted between "
        "reads — this is the unbounded-divergence failure mode the accepted race explicitly rules "
        "out"
    )

    # The accepted drift, and only the accepted drift: the row at the
    # boundary between page 1 and page 2 (Agent 20, the 10th newest of the
    # original 30) reappears — a duplicate, not a silent skip.
    overlap = set(page1_ids) & set(page2_ids)
    assert overlap == {"Agent 20"}, (
        f"expected exactly the boundary row to duplicate across the two pages under this "
        f"interleaving, got overlap {overlap} — either more drift than the accepted race allows, "
        "or the insert silently caused a row to vanish from both pages"
    )

    # No crash, no error envelope — a plain successful page, same shape as
    # every other paginated response.
    assert set(page2_body.keys()) == {"agents", "total"}
