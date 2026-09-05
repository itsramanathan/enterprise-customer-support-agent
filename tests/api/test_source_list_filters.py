"""TASK-0016.2 — `GET .../knowledge/sources` gains `?q=`, `?source_type=`
and `?status=` (`docs/specs/phase2-contracts.md` §16.3).

Offline, `FakeKnowledgeRepository`. The fake and the asyncpg
implementation must agree about what each filter selects, which is why
these run against the fake and `tests/api/test_repository_asyncpg.py`
covers the SQL shape: a filter list and a count that disagree is exactly
the lying-paginator defect §16.3 names, and it is invisible until an
operator pages past the end of a filtered list.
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
_NOW = datetime(2026, 8, 30, tzinfo=timezone.utc)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000301")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000302")
VIEWER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000003e2")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"


def _app_and_repo() -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(
        agents=[DEMO_AGENT],
        memberships=[
            MembershipRow(
                workspace_id=WORKSPACE_ID, workspace_name="Demo",
                user_id=VIEWER_USER_ID, role="viewer",
            )
        ],
    )
    app = create_app(SETTINGS)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _viewer(app: FastAPI) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=VIEWER_USER_ID, email=f"{VIEWER_USER_ID}@acme.com",
        settings=SETTINGS, now=lambda: _NOW,
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _crawl_config(*seed_urls: str) -> dict[str, object]:
    return {
        "seed_urls": list(seed_urls),
        "sitemap_urls": [],
        "allowed_domains": ["example.com"],
        "path_rules": {"allow": [], "deny": []},
        "max_pages": 50,
        "max_depth": 2,
        "allowed_ports": [],
        "schedule_enabled": False,
        "schedule_hours": 24,
    }


def test_q_matches_title_and_seed_url_case_insensitively() -> None:
    app, repository = _app_and_repo()
    client = _viewer(app)

    by_title = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["a"],
        source_type="text", title="Refund Policy",
    )
    by_seed = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["b"],
        source_type="url", title="Marketing site",
        crawl_config=_crawl_config("https://example.com/Refunds/overview"),
    )
    repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["c"],
        source_type="text", title="Shipping",
    )

    def _ids(q: str) -> set[str]:
        response = client.get(f"{_BASE}/sources", params={"q": q})
        assert response.status_code == 200, response.text
        return {source["id"] for source in response.json()["sources"]}

    # A source findable by its title but not by a substring of its seed
    # URL makes a corpus of hundreds unnavigable by the identifier the
    # operator actually remembers.
    assert _ids("refund") == {str(by_title), str(by_seed)}
    assert _ids("REFUND") == {str(by_title), str(by_seed)}
    assert _ids("example.com/refunds") == {str(by_seed)}
    assert _ids("nothing-matches-this") == set()


def test_q_longer_than_the_bound_is_refused() -> None:
    app, _ = _app_and_repo()
    client = _viewer(app)

    at_bound = client.get(f"{_BASE}/sources", params={"q": "x" * 200})
    assert at_bound.status_code == 200, at_bound.text

    over = client.get(f"{_BASE}/sources", params={"q": "x" * 201})
    # Refused, never truncated: a silently truncated search returns results
    # for a query the operator did not type.
    assert over.status_code == 422, over.text
    locs = [detail["loc"] for detail in over.json()["details"]["errors"]]
    assert ["query", "q"] in locs, over.text


def test_source_type_filter_selects_only_that_type() -> None:
    app, repository = _app_and_repo()
    client = _viewer(app)

    for source_type in ("text", "qa", "file", "url"):
        repository._seed_source(
            workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["x"],
            source_type=source_type, title=f"{source_type} source",
            crawl_config=_crawl_config("https://example.com/") if source_type == "url" else None,
        )

    for source_type in ("text", "qa", "file", "url"):
        response = client.get(f"{_BASE}/sources", params={"source_type": source_type})
        assert response.status_code == 200, response.text
        types = [source["source_type"] for source in response.json()["sources"]]
        assert types == [source_type], types

    # An unrecognised value is a 422 rather than a silently ignored filter,
    # because an ignored filter returns a superset the caller believes is a
    # subset.
    bad = client.get(f"{_BASE}/sources", params={"source_type": "webhook"})
    assert bad.status_code == 422, bad.text


def test_status_filter_distinguishes_active_disabled_and_never_trained() -> None:
    app, repository = _app_and_repo()
    client = _viewer(app)

    active = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["x"],
        title="Active", active_index=0,
    )
    never_trained = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["x"], title="Never trained",
    )
    disabled = repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["x"],
        title="Disabled", active_index=0,
    )
    repository._sources[disabled].disabled_at = _NOW

    def _ids(status: str) -> set[str]:
        response = client.get(f"{_BASE}/sources", params={"status": status})
        assert response.status_code == 200, response.text
        return {source["id"] for source in response.json()["sources"]}

    # Three different sets. A never-trained source appearing under `active`
    # is the case that matters: a source with no active version is not
    # serving and must not be listed among those that are (EXP-0010).
    assert _ids("active") == {str(active)}
    assert _ids("disabled") == {str(disabled)}
    assert _ids("never_trained") == {str(never_trained)}

    bad = client.get(f"{_BASE}/sources", params={"status": "training"})
    assert bad.status_code == 422, bad.text


def test_total_reflects_the_filter_not_the_whole_agent() -> None:
    app, repository = _app_and_repo()
    client = _viewer(app)

    for n in range(5):
        repository._seed_source(
            workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["x"],
            source_type="text", title=f"Text {n}",
        )
    repository._seed_source(
        workspace_id=WORKSPACE_ID, agent_id=AGENT_ID, contents=["x"],
        source_type="url", title="Site",
        crawl_config=_crawl_config("https://example.com/"),
    )

    unfiltered = client.get(f"{_BASE}/sources", params={"limit": 10, "offset": 0})
    assert unfiltered.status_code == 200, unfiltered.text
    assert unfiltered.json()["total"] == 6

    filtered = client.get(
        f"{_BASE}/sources", params={"source_type": "url", "limit": 10, "offset": 0}
    )
    assert filtered.status_code == 200, filtered.text
    # A 6 here is the lying paginator: count_sources ignoring a filter
    # list_sources applied tells the operator there are hundreds of matches
    # when there are four.
    assert filtered.json()["total"] == 1
    assert len(filtered.json()["sources"]) == 1

    by_q = client.get(f"{_BASE}/sources", params={"q": "Text", "limit": 2, "offset": 0})
    assert by_q.status_code == 200, by_q.text
    assert by_q.json()["total"] == 5
    assert len(by_q.json()["sources"]) == 2
