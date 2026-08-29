"""Slice 2 (spec §4, §5, §6, §7): agent config versioning, the lifecycle
state machine, agent mutations, and publish. A fake repository stands in
for Postgres so this runs offline — no network, no live database — but
every mutation routes through the REAL `write_audit_event` (slice 1)
against a fake connection, exactly like `tests/api/test_audit.py`, so the
"exactly one audit event per mutation" requirement is proven against real
code, not a fake's own bookkeeping.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient

from enterprise_support_agent.adapters.governance.audit import write_audit_event
from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentConfigVersionRow, AgentRow, MembershipRow

MODEL_ID = "test-fake-model-id"
SETTINGS = Settings(session_secret="a" * 32, default_agent_model_id=MODEL_ID)
SETTINGS_NO_DEFAULT_MODEL = Settings(session_secret="a" * 32)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
EDITOR_USER = uuid.UUID("00000000-0000-0000-0000-0000000000e1")
ADMIN_USER = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
VIEWER_USER = uuid.UUID("00000000-0000-0000-0000-0000000000f1")
NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)


class _FakeConnection:
    """Mirrors tests/api/test_audit.py's fake connection: `write_audit_event`
    is exercised for real, and every call it makes is recorded here."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, query: str, *args: object) -> None:
        self.calls.append((query, args))


@dataclass
class _FakeRepository:
    memberships: list[MembershipRow]
    agents: dict[uuid.UUID, AgentRow] = field(default_factory=dict)
    configs: dict[uuid.UUID, AgentConfigVersionRow] = field(default_factory=dict)
    audit_connection: _FakeConnection = field(default_factory=_FakeConnection)

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return any(m.workspace_id == workspace_id for m in self.memberships)

    async def list_agents(self, workspace_id: uuid.UUID) -> list[AgentRow]:
        return [a for a in self.agents.values() if a.workspace_id == workspace_id]

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        agent = self.agents.get(agent_id)
        return agent if agent is not None and agent.workspace_id == workspace_id else None

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        for m in self.memberships:
            if m.workspace_id == workspace_id and m.user_id == user_id:
                return m
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        return [m for m in self.memberships if m.user_id == user_id]

    async def create_agent(
        self, workspace_id: uuid.UUID, *, name: str, actor_user_id: uuid.UUID, reason: str | None, request_id: str
    ) -> AgentRow:
        agent_id = uuid.uuid4()
        agent = AgentRow(id=agent_id, workspace_id=workspace_id, name=name, status="draft", created_at=NOW, updated_at=NOW)
        self.agents[agent_id] = agent
        await write_audit_event(
            self.audit_connection,
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action="agent.create",
            resource_type="agent",
            resource_id=agent_id,
            request_id=request_id,
            reason=reason,
            after={"name": name},
        )
        return agent

    async def rename_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow:
        before_name = self.agents[agent_id].name
        updated = replace(self.agents[agent_id], name=name)
        self.agents[agent_id] = updated
        await write_audit_event(
            self.audit_connection,
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action="agent.rename",
            resource_type="agent",
            resource_id=agent_id,
            request_id=request_id,
            reason=reason,
            before={"name": before_name},
            after={"name": name},
        )
        return updated

    async def duplicate_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow:
        original = self.agents[agent_id]
        new_id = uuid.uuid4()
        new_name = name or f"{original.name} (copy)"
        new_agent = AgentRow(id=new_id, workspace_id=workspace_id, name=new_name, status="draft", created_at=NOW, updated_at=NOW)
        self.agents[new_id] = new_agent
        await write_audit_event(
            self.audit_connection,
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action="agent.duplicate",
            resource_type="agent",
            resource_id=new_id,
            request_id=request_id,
            reason=reason,
            before={"source_agent_id": str(agent_id)},
            after={"name": new_name},
        )
        return new_agent

    async def set_agent_status(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        expected_current_status: str,
        new_status: str,
        action: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow | None:
        # FIX A (agentic_loop review round 3): the caller's `new_status`
        # was decided against a status the ROUTE read on an earlier call,
        # which can be stale by the time this runs. Refuse rather than
        # blindly overwrite if the agent's actual current status no
        # longer matches what the route validated the transition
        # against — the route surfaces this as 409.
        current = self.agents[agent_id]
        if current.status != expected_current_status:
            return None
        updated = replace(current, status=new_status)
        self.agents[agent_id] = updated
        await write_audit_event(
            self.audit_connection,
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action=action,
            resource_type="agent",
            resource_id=agent_id,
            request_id=request_id,
            reason=reason,
            before={"status": expected_current_status},
            after={"status": new_status},
        )
        return updated

    async def get_draft_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        for c in self.configs.values():
            if c.workspace_id == workspace_id and c.agent_id == agent_id and c.status == "draft":
                return c
        return None

    async def get_active_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        agent = self.agents.get(agent_id)
        if agent is None or agent.active_version_id is None:
            return None
        # spec §4 (amended 2b887c6): production serves the active version
        # only while the agent is 'published'. An archived agent keeps its
        # pointer (restore needs it) but must not still serve — treat it
        # as having no active config.
        if agent.status != "published":
            return None
        return self.configs.get(agent.active_version_id)

    async def list_config_versions(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> list[AgentConfigVersionRow]:
        versions = [c for c in self.configs.values() if c.workspace_id == workspace_id and c.agent_id == agent_id]
        return sorted(versions, key=lambda c: c.version_number)

    async def upsert_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        instructions: str,
        model_id: str,
        temperature: float,
        guardrails: dict[str, Any],
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow:
        existing = await self.get_draft_config(workspace_id, agent_id)
        before: dict[str, Any] | None
        if existing is not None:
            before = {
                "instructions": existing.instructions,
                "model_id": existing.model_id,
                "temperature": existing.temperature,
                "guardrails": existing.guardrails,
            }
            row = replace(existing, instructions=instructions, model_id=model_id, temperature=temperature, guardrails=guardrails)
        else:
            before = None
            existing_versions = [c for c in self.configs.values() if c.agent_id == agent_id]
            next_version = max((c.version_number for c in existing_versions), default=0) + 1
            row = AgentConfigVersionRow(
                id=uuid.uuid4(),
                agent_id=agent_id,
                workspace_id=workspace_id,
                version_number=next_version,
                instructions=instructions,
                model_id=model_id,
                temperature=temperature,
                guardrails=guardrails,
                status="draft",
                created_by=actor_user_id,
                created_at=NOW,
                published_at=None,
            )
        self.configs[row.id] = row
        await write_audit_event(
            self.audit_connection,
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action="agent_config.draft_update",
            resource_type="agent_config_version",
            resource_id=row.id,
            request_id=request_id,
            reason=reason,
            before=before,
            after={"instructions": instructions, "model_id": model_id, "temperature": temperature, "guardrails": guardrails},
        )
        return row

    async def publish_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow | None:
        # Looks up the current draft itself rather than accepting a
        # pre-fetched draft_id from the caller (FIX 2 / TOCTOU): a route
        # that reads the draft on one call and publishes it by id on a
        # second call has a window where an editor's concurrent PUT lands
        # in between, publishing content the admin never saw. Returns
        # None when there is nothing to publish; the route surfaces 409.
        #
        # FIX A (round 3): also re-checks the AGENT's current status here,
        # not just what the route observed earlier — publishing an agent
        # a concurrent admin just archived would silently un-archive it.
        if self.agents[agent_id].status == "archived":
            return None
        draft = await self.get_draft_config(workspace_id, agent_id)
        if draft is None:
            return None
        draft_id = draft.id
        published = replace(self.configs[draft_id], status="published", published_at=NOW)
        self.configs[draft_id] = published
        agent = self.agents[agent_id]
        self.agents[agent_id] = replace(
            agent, status="published", active_version_id=draft_id, active_version_number=published.version_number
        )
        await write_audit_event(
            self.audit_connection,
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action="agent_config.publish",
            resource_type="agent_config_version",
            resource_id=draft_id,
            request_id=request_id,
            reason=reason,
            after={"version_number": published.version_number},
        )
        return published


def _draft_agent() -> AgentRow:
    return AgentRow(id=AGENT_ID, workspace_id=WORKSPACE_ID, name="Demo Agent", status="draft", created_at=NOW, updated_at=NOW)


def _memberships() -> list[MembershipRow]:
    return [
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=EDITOR_USER, role="editor"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=ADMIN_USER, role="admin"),
        MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=VIEWER_USER, role="viewer"),
    ]


def _client(repository: _FakeRepository, *, settings: Settings = SETTINGS) -> TestClient:
    from enterprise_support_agent.api.routes.v1 import get_repository

    app = create_app(settings, now=lambda: NOW)
    app.dependency_overrides[get_repository] = lambda: repository
    # raise_server_exceptions=False: the DEFAULT_AGENT_MODEL_ID-unset test
    # exercises install_error_handlers' generic 500 path exactly as a real
    # deployment would see it, rather than re-raising in-process.
    return TestClient(app, raise_server_exceptions=False)


def _cookie_for(user_id: uuid.UUID, *, settings: Settings = SETTINGS) -> str:
    return auth.issue_session(user_id=user_id, email="u@acme.com", settings=settings, now=lambda: NOW)


def _draft_body(**overrides: Any) -> dict[str, Any]:
    body = {"instructions": "Be helpful.", "model_id": MODEL_ID, "temperature": 0.3, "guardrails": {"pii": True}}
    body.update(overrides)
    return body


# --- headline guarantee: draft edits never touch active_version_id ---------


def test_editing_a_draft_does_not_change_active_version_id() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())

    assert response.status_code == 200
    assert repository.agents[AGENT_ID].active_version_id is None

    config_response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config")
    assert config_response.json() == {"config": None}


# --- publish -----------------------------------------------------------


def test_publish_repoints_active_version_id_and_stamps_published_at() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())

    admin_client = _client(repository)
    admin_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))
    response = admin_client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish", json={"reason": "go live"})

    assert response.status_code == 200
    body = response.json()["config"]
    assert body["status"] == "published"
    assert body["published_at"] is not None
    assert repository.agents[AGENT_ID].active_version_id == uuid.UUID(body["id"])
    assert repository.agents[AGENT_ID].status == "published"

    displayed = admin_client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config")
    assert displayed.json()["config"]["id"] == body["id"]


def test_edit_after_publish_forks_a_new_draft_and_leaves_published_row_unchanged() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    editor_client = _client(repository)
    editor_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    editor_client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())

    admin_client = _client(repository)
    admin_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))
    published = admin_client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish", json={}).json()["config"]
    assert published["version_number"] == 1

    second_edit = editor_client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft",
        json=_draft_body(instructions="Be even more helpful."),
    )

    assert second_edit.status_code == 200
    new_draft = second_edit.json()["config"]
    assert new_draft["version_number"] == 2
    assert new_draft["id"] != published["id"]

    still_published = repository.configs[uuid.UUID(published["id"])]
    assert still_published.status == "published"
    assert still_published.instructions == "Be helpful."

    active_display = editor_client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config")
    assert active_display.json()["config"]["id"] == published["id"]


def test_editor_is_refused_publish() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish", json={})

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_admin_is_allowed_to_publish() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    editor_client = _client(repository)
    editor_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    editor_client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())

    admin_client = _client(repository)
    admin_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))
    response = admin_client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish", json={})

    assert response.status_code == 200


# --- audit: exactly one event per mutation, real write_audit_event ----------


def test_every_mutation_writes_exactly_one_audit_event_with_actor_reason_and_request_id() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft",
        json=_draft_body(reason="quarterly tune-up"),
        headers={"X-Request-ID": "req-fixed-42"},
    )
    assert response.status_code == 200

    assert len(repository.audit_connection.calls) == 1
    query, args = repository.audit_connection.calls[0]
    assert "INSERT INTO audit_events" in query
    assert EDITOR_USER in args
    assert "quarterly tune-up" in args
    assert "req-fixed-42" in args


def test_create_agent_writes_exactly_one_audit_event() -> None:
    repository = _FakeRepository(memberships=_memberships())
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents", json={"name": "New Agent", "reason": "onboarding"})

    assert response.status_code == 201
    assert len(repository.audit_connection.calls) == 1
    _, args = repository.audit_connection.calls[0]
    assert EDITOR_USER in args
    assert "onboarding" in args


def test_publish_writes_exactly_one_audit_event_though_it_touches_two_tables() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    editor_client = _client(repository)
    editor_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    editor_client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())
    calls_before_publish = len(repository.audit_connection.calls)

    admin_client = _client(repository)
    admin_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))
    admin_client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish", json={"reason": "release"})

    assert len(repository.audit_connection.calls) == calls_before_publish + 1


# --- lifecycle state machine / 409 -----------------------------------------


def test_editor_can_archive_a_never_published_draft_agent() -> None:
    # draft->archived: allowed per spec amendment 291e15a. Archiving an
    # agent that never published changes nothing anyone can see, so it
    # stays editor tier (§3's amended role matrix gates by production
    # impact, not by verb).
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"status": "archived"})

    assert response.status_code == 200
    assert response.json()["agent"]["status"] == "archived"


def _published_agent() -> AgentRow:
    return replace(_draft_agent(), status="published", active_version_id=uuid.uuid4(), active_version_number=1)


def test_editor_is_refused_archiving_a_published_agent() -> None:
    # Archiving a live agent takes it out of production — the same impact
    # as unpublishing — so it requires admin even though "archive" sits at
    # editor tier for a never-published agent.
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _published_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"status": "archived"})

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_editor_is_refused_restoring_a_previously_published_agent() -> None:
    archived_but_was_published = replace(_published_agent(), status="archived")
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: archived_but_was_published})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"status": "draft"})

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_admin_archive_then_restore_round_trip_on_a_published_agent() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _published_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))

    archived = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"status": "archived"})
    assert archived.status_code == 200
    assert archived.json()["agent"]["status"] == "archived"

    restored = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"status": "draft"})
    assert restored.status_code == 200
    # derive_status: active_version_id is still set, so restoring a
    # previously-published agent lands back on "published", not "draft"
    # literally (see domain/agents.py docstring).
    assert restored.json()["agent"]["status"] == "published"


def test_patching_status_to_published_directly_is_409() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"status": "published"})

    assert response.status_code == 409


# --- DEFAULT_AGENT_MODEL_ID fail-closed -------------------------------------


def test_default_agent_model_id_unset_refuses_rather_than_guessing() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository, settings=SETTINGS_NO_DEFAULT_MODEL)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER, settings=SETTINGS_NO_DEFAULT_MODEL))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"


# --- GET config/draft is read-only ------------------------------------------


def test_get_draft_on_agent_with_no_draft_returns_null_config_and_defaults_and_creates_nothing() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft")

    assert response.status_code == 200
    body = response.json()
    assert body["config"] is None
    assert body["defaults"] == {"instructions": "", "model_id": MODEL_ID, "temperature": 0.20, "guardrails": {}}
    assert repository.configs == {}


# --- FIX 1 / FIX 3: request-body validation, a class of bug -----------------
# Spec §6 makes all four PUT .../config/draft fields required. Route-literal
# defaults for the missing ones would silently wipe a published agent's
# instructions/temperature/guardrails on a partial PUT — an admin then
# publishes the diff they were shown, not what they actually approved.


def test_put_draft_missing_instructions_is_422_validation_error() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    body = _draft_body()
    del body["instructions"]

    response = client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert repository.configs == {}


def test_put_draft_missing_temperature_is_422_validation_error() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    body = _draft_body()
    del body["temperature"]

    response = client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_put_draft_missing_guardrails_is_422_validation_error() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    body = _draft_body()
    del body["guardrails"]

    response = client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_put_draft_missing_model_id_is_422_validation_error() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    body = _draft_body()
    del body["model_id"]

    response = client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_put_draft_does_not_silently_wipe_a_published_agents_instructions() -> None:
    # The exact failure scenario from the review: an editor sends only
    # model_id, and the fields the review flagged must NOT be silently
    # zeroed by a route-literal default. This now 422s instead.
    published = replace(
        AgentConfigVersionRow(
            id=uuid.uuid4(),
            agent_id=AGENT_ID,
            workspace_id=WORKSPACE_ID,
            version_number=1,
            instructions="Escalate billing disputes to tier 2.",
            model_id=MODEL_ID,
            temperature=0.2,
            guardrails={},
            status="published",
            created_by=EDITOR_USER,
            created_at=NOW,
            published_at=NOW,
        )
    )
    agent = replace(_draft_agent(), status="published", active_version_id=published.id, active_version_number=1)
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: agent}, configs={published.id: published})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json={"model_id": MODEL_ID}
    )

    assert response.status_code == 422
    # No draft was ever created, and the published row is untouched.
    assert repository.configs[published.id].instructions == "Escalate billing disputes to tier 2."
    assert not any(c.status == "draft" for c in repository.configs.values())


def test_put_draft_wrong_type_temperature_is_422_not_a_500() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft",
        json=_draft_body(temperature="hot"),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_create_agent_missing_name_is_422_validation_error() -> None:
    repository = _FakeRepository(memberships=_memberships())
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents", json={"reason": "onboarding"})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


# --- FIX 2: publish has no read-then-write TOCTOU window ---------------------


def test_publish_with_no_draft_is_409_not_a_500() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish", json={})

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


# --- FIX 4: an archived agent serves no active config ------------------------


def test_archived_agent_config_is_null_even_though_active_version_id_is_still_set() -> None:
    published_id = uuid.uuid4()
    published = AgentConfigVersionRow(
        id=published_id,
        agent_id=AGENT_ID,
        workspace_id=WORKSPACE_ID,
        version_number=1,
        instructions="Escalate billing disputes to tier 2.",
        model_id=MODEL_ID,
        temperature=0.2,
        guardrails={},
        status="published",
        created_by=EDITOR_USER,
        created_at=NOW,
        published_at=NOW,
    )
    archived_agent = replace(
        _draft_agent(), status="archived", active_version_id=published_id, active_version_number=1
    )
    repository = _FakeRepository(
        memberships=_memberships(), agents={AGENT_ID: archived_agent}, configs={published_id: published}
    )
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(VIEWER_USER))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config")

    # The pointer is unchanged (restore still needs it) but production must
    # not serve it while the agent is archived (spec §4, amended 2b887c6).
    assert response.status_code == 200
    assert response.json() == {"config": None}
    assert repository.agents[AGENT_ID].active_version_id == published_id


# --- FIX A: set_agent_status refuses on a stale expected_current_status ----


async def _call_set_agent_status_directly(repository: "_FakeRepository", *, expected: str, new_status: str) -> AgentRow | None:
    return await repository.set_agent_status(
        WORKSPACE_ID,
        AGENT_ID,
        expected_current_status=expected,
        new_status=new_status,
        action="agent.archive",
        actor_user_id=ADMIN_USER,
        reason=None,
        request_id="req-direct",
    )


def test_set_agent_status_refuses_when_the_expected_current_status_is_stale() -> None:
    import asyncio

    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _published_agent()})
    # Simulate a concurrent mutation: by the time this call's transaction
    # would run, the agent is no longer "published" as the caller expects.
    repository.agents[AGENT_ID] = replace(repository.agents[AGENT_ID], status="archived")

    result = asyncio.run(_call_set_agent_status_directly(repository, expected="published", new_status="archived"))

    assert result is None
    calls_before = len(repository.audit_connection.calls)
    assert calls_before == 0  # no audit event for a refused mutation


# --- FIX B: temperature is bounded to fit NUMERIC(3,2) ----------------------


def test_put_draft_temperature_above_upper_bound_is_422() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft",
        json=_draft_body(temperature=10.0),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_put_draft_temperature_below_lower_bound_is_422() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft",
        json=_draft_body(temperature=-3.0),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_put_draft_temperature_at_bounds_is_accepted() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    low = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body(temperature=0.0)
    )
    high = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body(temperature=2.0)
    )

    assert low.status_code == 200
    assert high.status_code == 200


# --- FIX C: reason-only-optional routes tolerate an absent body ------------


def test_publish_with_no_body_at_all_is_not_422() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    editor_client = _client(repository)
    editor_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))
    editor_client.put(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft", json=_draft_body())

    admin_client = _client(repository)
    admin_client.cookies.set(auth.SESSION_COOKIE, _cookie_for(ADMIN_USER))
    response = admin_client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/publish")

    assert response.status_code == 200


def test_duplicate_with_no_body_at_all_is_not_422() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/duplicate")

    assert response.status_code == 201


def test_patch_agent_with_no_body_at_all_is_not_422() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}")

    assert response.status_code == 200


# --- FIX D: whitespace-only required fields are rejected, not accepted -----


def test_create_agent_whitespace_only_name_is_422() -> None:
    repository = _FakeRepository(memberships=_memberships())
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents", json={"name": "   "})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_put_draft_whitespace_only_model_id_is_422() -> None:
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.put(
        f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config/draft",
        json=_draft_body(model_id="   "),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_create_agent_name_is_stripped() -> None:
    repository = _FakeRepository(memberships=_memberships())
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.post(f"/api/v1/workspaces/{WORKSPACE_ID}/agents", json={"name": "  Support Bot  "})

    assert response.status_code == 201
    assert response.json()["agent"]["name"] == "Support Bot"


def test_patch_agent_whitespace_only_name_is_treated_as_not_provided() -> None:
    # PATCH's `name` is optional, unlike CreateAgentBody.name /
    # DraftConfigBody.model_id: the pre-refactor route silently treated a
    # blank name as "no rename requested" rather than rejecting it, and
    # this restores that exact semantic rather than newly rejecting it.
    repository = _FakeRepository(memberships=_memberships(), agents={AGENT_ID: _draft_agent()})
    client = _client(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(EDITOR_USER))

    response = client.patch(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}", json={"name": "   "})

    assert response.status_code == 200
    assert response.json()["agent"]["name"] == "Demo Agent"
