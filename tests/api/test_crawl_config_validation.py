"""TASK-0016.2 — `crawl_config` validation is fail-closed at the boundary
(`docs/specs/phase2-contracts.md` §16.1, shape frozen in §14.9).

Every claim here is phrased in `TASK-0016.risk.yaml`'s surface
`corpus-management-ui` about a REQUEST, so all but two of these drive the
real `POST .../knowledge/sources` route rather than calling the parser: an
out-of-range value that the parser refuses but the route silently repairs
would satisfy a parser-only test and still ship the defect. The two
exceptions — the `allowed_domains` default and path-rule precedence — are
facts about the pure module itself (`knowledge/crawl_config.py`, no I/O),
which `.4`'s form preview also consumes, so they are asserted there
directly.

`knowledge.crawl_config` is imported INSIDE those two tests rather than at
module scope on purpose: a module-scope import of a module that does not
exist yet aborts collection for the whole file, which would make the RED
commit's evidence one collection error instead of nine named failures.

Offline: `FakeKnowledgeRepository`, no live Postgres. The address-policy
refusal is proven with a loopback literal, which
`knowledge/url/address_policy.py::classify_host_literal` refuses
synchronously with no DNS — see that module's own proofs for the rest.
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

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000101")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000102")
EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000001e1")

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
                user_id=EDITOR_USER_ID, role="editor",
            )
        ],
    )
    app = create_app(SETTINGS)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _editor(app: FastAPI) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=EDITOR_USER_ID, email=f"{EDITOR_USER_ID}@acme.com",
        settings=SETTINGS, now=lambda: _NOW,
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _config(**overrides: object) -> dict[str, object]:
    """A crawl_config that is valid in every field, so a test that
    overrides ONE field proves that field and nothing else."""
    config: dict[str, object] = {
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
    config.update(overrides)
    return config


def _post(client: TestClient, config: dict[str, object], *, title: str = "Docs site"):
    return client.post(
        f"{_BASE}/sources",
        json={"source_type": "url", "title": title, "crawl_config": config},
    )


def _locs(response) -> list[list[object]]:
    return [detail["loc"] for detail in response.json()["details"]["errors"]]


def test_seed_urls_below_one_or_above_twenty_are_refused() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    empty = _post(client, _config(seed_urls=[]))
    assert empty.status_code == 422, empty.text

    twenty_one = _post(
        client, _config(seed_urls=[f"https://example.com/p{n}" for n in range(21)])
    )
    assert twenty_one.status_code == 422, twenty_one.text

    # Not merely refused — nothing was stored, and in particular no
    # truncated 20-entry list survived the refusal.
    assert repository._sources == {}

    # The bound itself is inclusive at both ends.
    assert _post(client, _config(seed_urls=["https://example.com/a"])).status_code == 201
    assert _post(
        client, _config(seed_urls=[f"https://example.com/q{n}" for n in range(20)])
    ).status_code == 201


def test_sitemap_urls_above_five_are_refused() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    six = _post(client, _config(sitemap_urls=[f"https://example.com/s{n}.xml" for n in range(6)]))
    assert six.status_code == 422, six.text
    assert repository._sources == {}, "a 6-entry sitemap list must not be accepted-and-trimmed"

    five = _post(client, _config(sitemap_urls=[f"https://example.com/s{n}.xml" for n in range(5)]))
    assert five.status_code == 201, five.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    assert len(stored["sitemap_urls"]) == 5  # type: ignore[arg-type]


def test_allowed_domains_defaults_to_the_seed_hosts() -> None:
    from enterprise_support_agent.knowledge.crawl_config import parse_crawl_config

    raw = _config(seed_urls=["https://a.example.com/x", "https://b.example.com/y",
                             "https://a.example.com/z"])
    del raw["allowed_domains"]

    parsed = parse_crawl_config(raw, max_pages_cap=200)

    # Exactly the seed hosts: never empty, never a wildcard, and never a
    # host that is not a seed host — any of which would let the crawl leave
    # the sites the operator named.
    assert parsed.allowed_domains == ("a.example.com", "b.example.com")


def test_deny_wins_over_allow_in_path_rules() -> None:
    from enterprise_support_agent.knowledge.crawl_config import (
        is_path_allowed,
        parse_crawl_config,
    )

    parsed = parse_crawl_config(
        _config(path_rules={"allow": ["/docs"], "deny": ["/docs/internal"]}),
        max_pages_cap=200,
    )

    assert is_path_allowed(parsed, "/docs/public") is True
    # Matches BOTH an allow rule and a deny rule: precedence resolved the
    # permissive way is how an excluded section of a site gets crawled.
    assert is_path_allowed(parsed, "/docs/internal/secrets") is False
    assert is_path_allowed(parsed, "/blog") is False


def test_max_pages_above_the_configured_cap_is_refused_not_clamped() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)
    cap = SETTINGS.knowledge_crawl_max_pages

    over = _post(client, _config(max_pages=cap + 1))
    assert over.status_code == 422, over.text
    # A clamp is the specific defect: 2xx with a bound the operator never
    # chose. Nothing was written at all.
    assert repository._sources == {}

    at_cap = _post(client, _config(max_pages=cap))
    assert at_cap.status_code == 201, at_cap.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None and stored["max_pages"] == cap

    assert _post(client, _config(max_pages=0)).status_code == 422


def test_max_depth_above_five_is_refused() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    six = _post(client, _config(max_depth=6))
    assert six.status_code == 422, six.text
    assert repository._sources == {}, "max_depth 6 must not be accepted with 5 stored"

    assert _post(client, _config(max_depth=5)).status_code == 201
    assert _post(client, _config(max_depth=-1)).status_code == 422


def test_schedule_hours_other_than_24_or_168_is_refused() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    for third_value in (0, 1, 72, -24, 169):
        response = _post(client, _config(schedule_hours=third_value))
        assert response.status_code == 422, f"schedule_hours={third_value}: {response.text}"

    assert repository._sources == {}, "no third value may be coerced to the nearest legal one"

    assert _post(client, _config(schedule_hours=24)).status_code == 201
    assert _post(client, _config(schedule_hours=168)).status_code == 201


def test_respect_robots_in_the_body_is_refused_not_ignored() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    for value in (False, True):
        response = _post(client, _config(respect_robots=value))
        # Silent ignoring is the worse failure: an operator who sends
        # respect_robots: false and reads a 201 believes robots is off.
        assert response.status_code == 422, f"respect_robots={value}: {response.text}"
        assert ["body", "crawl_config", "respect_robots"] in _locs(response), response.text

    assert repository._sources == {}


def test_a_seed_url_refused_by_the_address_policy_is_a_422_at_its_index() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    seeds = [
        "https://example.com/a",
        "https://example.com/b",
        "https://example.com/c",
        "https://127.0.0.1/admin",  # index 3 — loopback, refused by §14.2
        "https://example.com/e",
    ]
    response = _post(client, _config(seed_urls=seeds, allowed_domains=["example.com"]))

    assert response.status_code == 422, response.text
    # The INDEX matters: an operator pasting twenty URLs must not have to
    # guess which one was the problem.
    assert ["body", "crawl_config", "seed_urls", 3] in _locs(response), response.text
    assert repository._sources == {}

    # No second, more permissive admission opinion lives in crawl_config.py:
    # the other private-range forms the address policy refuses are refused
    # here too, without this test enumerating the policy's own 27 proofs.
    for forbidden in ("https://10.0.0.5/x", "https://[::1]/x", "https://169.254.169.254/latest"):
        refused = _post(client, _config(seed_urls=[forbidden]))
        assert refused.status_code == 422, f"{forbidden}: {refused.text}"
