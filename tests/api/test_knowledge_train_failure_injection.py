"""TASK-0004 group (f), surface 2 e2e claim support: "a transport failure
injected mid-train surfaces as a failed job with a visible error in the
UI, previous answers still serving" (`.harness/tasks/TASK-0004.risk.yaml`).

The browser cannot flip `Settings.knowledge_ingestion_failure_injection`
mid-suite (it is process-wide, resolved once at app construction) without
restarting the app container — unacceptable inside a spec (F1's normal
train journeys run against the SAME live stack as F3's failure-injection
journey). So the seam is a per-request OPT-IN: `POST .../train` accepts an
`inject_failure: bool` body field. It is honoured — actually causing
`InlineIngestionRunner`'s `fail_injected=True` path — ONLY when BOTH
`Settings.knowledge_ingestion_failure_injection` is on AND
`Settings.environment` is `development`/`test` (the same guard
`Settings._validate_knowledge_chunking` already enforces at construction
for the flag itself, `api/config.py`). Anywhere else — the flag off, an
opt-in with no arming — the field is refused with 422, never silently
ignored (a silently-ignored opt-in would let a caller believe they'd
tested the failure path when they hadn't) and NEVER causes a real
transport failure outside development/test, so this can never fire in
production: an attacker (or a mistaken caller) with editor access in
production gets 422, not an injected failure, no matter what they send,
because `environment` is fixed at process start and is never
`development`/`test` in a production deployment.

Offline, `FakeKnowledgeRepository`, same house style as
test_knowledge_sources.py.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._knowledge_fake_repository import FakeKnowledgeRepository

_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)
WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
EDITOR_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000e1")

DEMO_AGENT = AgentRow(
    id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft",
    created_at=_NOW, updated_at=_NOW,
)

_BASE = f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/knowledge"


def _app_and_repo(settings: Settings) -> tuple[FastAPI, FakeKnowledgeRepository]:
    repository = FakeKnowledgeRepository(
        agents=[DEMO_AGENT],
        memberships=[MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER_ID, role="editor")],
    )
    app = create_app(settings, now=lambda: _NOW)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository
    return app, repository


def _editor(app: FastAPI) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(
        user_id=EDITOR_USER_ID, email="editor@acme.com", settings=SETTINGS_FOR_SESSION, now=lambda: _NOW
    )
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


SETTINGS_FOR_SESSION = Settings(session_secret="a" * 32)


def _create_text_source(client: TestClient) -> dict:
    resp = client.post(
        f"{_BASE}/sources",
        json={"source_type": "text", "title": "Doc 1", "content": "hello world " * 5},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["source"]


def test_inject_failure_is_honoured_when_armed_and_in_a_dev_or_test_environment() -> None:
    """flag on + ENVIRONMENT=test + inject_failure=true -> the job fails
    visibly, and the source's previously-active version keeps serving."""
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.test,
        knowledge_ingestion_failure_injection=True,
    )
    app, repo = _app_and_repo(settings)
    client = _editor(app)
    source = _create_text_source(client)

    # First train succeeds normally (no opt-in) so there is a real active
    # version to prove keeps serving after the injected failure below.
    first = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert first.status_code == 202, first.text
    assert first.json()["job"]["status"] == "succeeded"

    client.put(f"{_BASE}/sources/{source['id']}", json={"content": "updated content " * 5})

    injected = client.post(f"{_BASE}/sources/{source['id']}/train", json={"inject_failure": True})
    assert injected.status_code == 202, injected.text
    job = injected.json()["job"]
    assert job["status"] == "failed", job
    assert job["error"], "an injected failure must leave a user-visible error message"

    refreshed = client.get(f"{_BASE}/sources/{source['id']}")
    assert refreshed.json()["source"]["active_version"]["version"] == 1, (
        "the previously-active version must keep serving after an injected failure"
    )


def test_inject_failure_is_refused_422_when_the_flag_is_off() -> None:
    """The seam must never be silently ignored: an opt-in with no arming
    is a 422, not a normal train."""
    settings = Settings(session_secret="a" * 32, environment=Environment.test)
    assert settings.knowledge_ingestion_failure_injection is False
    app, _ = _app_and_repo(settings)
    client = _editor(app)
    source = _create_text_source(client)

    resp = client.post(f"{_BASE}/sources/{source['id']}/train", json={"inject_failure": True})
    assert resp.status_code == 422, resp.text


def test_inject_failure_is_refused_422_outside_development_or_test_even_if_flag_were_settable() -> None:
    """`Settings` itself already refuses `knowledge_ingestion_failure_injection=True`
    outside development/test at construction (api/config.py's
    `_validate_knowledge_chunking`) — so a production Settings can never
    even be built with the flag on. This test proves the ROUTE'S OWN guard
    independently by constructing a flag-off, non-dev Settings and
    confirming the opt-in still 422s, so the route is not silently relying
    on a caller never being able to construct the disallowed combination."""
    # TASK-0010 group (c): a non-dev/test Settings must also select
    # knowledge_job_execution="worker" — "inline" is refused outside
    # development|test at construction (api/config.py), independent of
    # this test's own failure-injection claim.
    # TASK-0012 (§13.5/§13.7): same reasoning for knowledge_malware_scanner
    # — "none" (the default) is refused outside development|test unless
    # the unavailable policy is "skip".
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.staging,
        # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
        # outside development|test, so an explicit provider with its complete
        # base-URL/model/key triple is what licenses this construction --
        # same precedent as knowledge_job_execution="worker" and
        # knowledge_malware_scanner="clamd".
        knowledge_embedding_provider="openai_compatible",
        knowledge_embedding_base_url="https://embeddings.invalid/v1",
        knowledge_embedding_model="fixture-embed-model",
        knowledge_embedding_api_key="sk-fixture-key",
        knowledge_job_execution="worker",
        knowledge_malware_scanner="clamd",
    )
    app, _ = _app_and_repo(settings)
    client = _editor(app)
    source = _create_text_source(client)

    resp = client.post(f"{_BASE}/sources/{source['id']}/train", json={"inject_failure": True})
    assert resp.status_code == 422, resp.text


def test_train_without_the_opt_in_field_is_unaffected_even_with_the_flag_armed() -> None:
    """Arming the seam for the suite (flag on, dev/test) must not turn
    EVERY train into a failure — only requests that explicitly opt in.
    This is what lets F1's normal train journeys and F3's failure-injection
    journey share one live stack."""
    settings = Settings(
        session_secret="a" * 32,
        environment=Environment.development,
        knowledge_ingestion_failure_injection=True,
    )
    app, _ = _app_and_repo(settings)
    client = _editor(app)
    source = _create_text_source(client)

    resp = client.post(f"{_BASE}/sources/{source['id']}/train")
    assert resp.status_code == 202, resp.text
    assert resp.json()["job"]["status"] == "succeeded", resp.json()
