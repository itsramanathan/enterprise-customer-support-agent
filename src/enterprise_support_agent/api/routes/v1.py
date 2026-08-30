"""The `/api/v1` mount point (Phase 0 gap register item 3: "Application
API — versioned HTTP/realtime boundary"). Slice 1 added auth/tenancy and
the read-only agent endpoints. Slice 2 (spec §4, §6, §7) adds the real
lifecycle — create/rename/duplicate/archive/restore — and
`AgentConfigVersion` persistence: draft edits never touch
`agents.active_version_id`, so a draft edit provably cannot change served
behavior until `POST .../config/publish` repoints it.

Every mutating handler here does the same three things: (1) validate the
requested transition against `domain.agents` before touching the
repository, since `apply_transition`/`derive_status` are the one place
the state machine's "anything else -> 409" rule lives; (2) call one
repository method that performs the mutation and writes exactly one
audit event in the same transaction (spec §5); (3) return the fresh
`AgentRow`/`AgentConfigVersionRow`, serialized.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, field_validator

from enterprise_support_agent.api.config import Settings, get_request_settings
from enterprise_support_agent.api.errors import ConflictError, ForbiddenError, NotFoundError
from enterprise_support_agent.api.repository import (
    AgentConfigVersionRow,
    AgentRow,
    DefaultModelIdMissingError,
    MembershipRow,
    WorkspaceAgentRepository,
)
from enterprise_support_agent.api.request_context import get_request_id
from enterprise_support_agent.api.tenancy import (
    get_repository_for_tenancy as get_repository,
)
from enterprise_support_agent.api.tenancy import ROLE_LEVELS, require_membership, require_session
from enterprise_support_agent.domain.agents import AgentTransitionError, apply_transition, derive_status

# Default config values GET .../config/draft's `defaults` payload falls
# back to when the agent has never published (spec §4, §6) — surfaced to
# the client, never substituted for a missing PUT field (agentic_loop
# review FIX 1/3: all four config fields are required on PUT, see
# DraftConfigBody below). These deliberately mirror
# migrations/versions/0004_agent_config_versions.py's column defaults;
# that migration is applied and immutable (INV-DB-0001) so it can't
# import these, and the dependency direction would be wrong anyway (a
# migration importing application code). The two are kept in sync by
# tests/api/test_config_defaults_drift.py instead, which parses the
# migration's DDL and compares — an unexercised DB default is still a
# drift hazard (a future seed, backfill, ops INSERT, or `ALTER COLUMN
# ... SET DEFAULT` can pick it up and silently disagree with the API
# contract), not a reason to skip guarding it just because nothing in
# this codebase currently relies on it (agentic_loop review round 3).
# Only `model_id` is externally configured (DEFAULT_AGENT_MODEL_ID) —
# these are literal, not model ids.
DEFAULT_INSTRUCTIONS = ""
DEFAULT_TEMPERATURE = 0.20
DEFAULT_GUARDRAILS: dict[str, Any] = {}

router = APIRouter(prefix="/api/v1")


def _reject_blank(value: str) -> str:
    """A required field must not be whitespace-only (agentic_loop review
    round 3, FIX D): `Field(min_length=1)` alone counts raw characters, so
    "   " passed it. Mirrors the pre-refactor `_require_str`'s `.strip()`
    check, and returns the stripped value so trailing/leading whitespace
    doesn't survive into storage."""
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


def _blank_means_absent(value: str | None) -> str | None:
    """For an OPTIONAL name field (PATCH, duplicate): the pre-refactor
    route silently treated a whitespace-only name as "no rename/name
    requested" rather than rejecting it (`isinstance(name, str) and
    name.strip()`). This restores that exact, narrower semantic —
    deliberately different from `_reject_blank` above, which is for
    fields spec §6 makes required (create's `name`, draft's `model_id`)."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class CreateAgentBody(BaseModel):
    name: str
    reason: str | None = None

    _validate_name = field_validator("name")(_reject_blank)


class UpdateAgentBody(BaseModel):
    name: str | None = None
    status: str | None = None
    reason: str | None = None

    _validate_name = field_validator("name")(_blank_means_absent)


class DuplicateAgentBody(BaseModel):
    name: str | None = None
    reason: str | None = None

    _validate_name = field_validator("name")(_blank_means_absent)


class DraftConfigBody(BaseModel):
    """Spec §6: all four fields are required on PUT — no partial-update
    semantic exists. A missing or wrong-typed field 422s (FastAPI's own
    RequestValidationError handler, already installed, produces spec §6's
    `validation_error` envelope) rather than a route-literal default
    silently substituting for it (agentic_loop review FIX 1: that could
    wipe a published agent's instructions on the next publish) or an
    unhandled asyncpg type error surfacing as a generic 500 (FIX 3).

    `temperature` is bounded to [0.0, 2.0] (FIX B): the column is
    NUMERIC(3,2), max magnitude 9.99, so an out-of-range value used to
    reach Postgres and 500 rather than 422 at the validation layer — the
    exact class FIX 3 was meant to close. 0–2 is the conventional
    sampling range and comfortably fits the column."""

    instructions: str
    model_id: str
    temperature: float = Field(ge=0.0, le=2.0)
    guardrails: dict[str, Any]
    reason: str | None = None

    _validate_model_id = field_validator("model_id")(_reject_blank)


class PublishBody(BaseModel):
    reason: str | None = None


def _serialize_agent(agent: AgentRow) -> dict[str, object]:
    return {
        "id": str(agent.id),
        "workspace_id": str(agent.workspace_id),
        "name": agent.name,
        "status": agent.status,
        "created_at": agent.created_at.isoformat(),
        "updated_at": agent.updated_at.isoformat(),
        "active_version_id": str(agent.active_version_id) if agent.active_version_id else None,
        "active_version_number": agent.active_version_number,
    }


def _serialize_config_version(version: AgentConfigVersionRow) -> dict[str, object]:
    return {
        "id": str(version.id),
        "agent_id": str(version.agent_id),
        "version_number": version.version_number,
        "instructions": version.instructions,
        "model_id": version.model_id,
        "temperature": version.temperature,
        "guardrails": version.guardrails,
        "status": version.status,
        "created_by": str(version.created_by),
        "created_at": version.created_at.isoformat(),
        "published_at": version.published_at.isoformat() if version.published_at else None,
    }


def _config_fields(version: AgentConfigVersionRow) -> dict[str, object]:
    return {
        "instructions": version.instructions,
        "model_id": version.model_id,
        "temperature": version.temperature,
        "guardrails": version.guardrails,
    }


def _default_config_fields(settings: Settings) -> dict[str, object]:
    if not settings.default_agent_model_id:
        raise DefaultModelIdMissingError(
            "DEFAULT_AGENT_MODEL_ID is not configured; refusing to substitute a guessed model id."
        )
    return {
        "instructions": DEFAULT_INSTRUCTIONS,
        "model_id": settings.default_agent_model_id,
        "temperature": DEFAULT_TEMPERATURE,
        "guardrails": DEFAULT_GUARDRAILS,
    }


def _serialize_membership(membership: MembershipRow) -> dict[str, object]:
    return {"id": str(membership.workspace_id), "name": membership.workspace_name, "role": membership.role}


async def _require_agent(
    repository: WorkspaceAgentRepository, workspace_id: uuid.UUID, agent_id: uuid.UUID
) -> AgentRow:
    agent = await repository.get_agent(workspace_id, agent_id)
    if agent is None:
        raise NotFoundError(f"Agent {agent_id} was not found.")
    return agent


@router.get("/")
async def v1_root() -> dict[str, str]:
    return {"version": "v1"}


@router.get("/workspaces")
async def list_workspaces(
    request: Request,
    settings: Settings = Depends(get_request_settings),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, list[dict[str, object]]]:
    session = require_session(request, settings)
    memberships = await repository.list_memberships_for_user(session.user_id)
    return {"workspaces": [_serialize_membership(m) for m in memberships]}


# Server-owned ceiling on `limit`. A caller-chosen page size with no upper
# bound is not pagination — `?limit=1000000` pulls the whole table and the
# response is unbounded again, which is the defect this route was just fixed
# to close. 200 is comfortably above any page a UI renders (the dashboard
# asks for 25) while staying a bounded response.
MAX_PAGE_SIZE = 200


def require_limit_when_offset_given(limit: int | None, offset: int | None, *, max_page_size: int = MAX_PAGE_SIZE) -> None:
    """Shared "offset requires limit" guard (spec §6.1, amendment
    2026-08-26 / DEC-0005-G), extracted here rather than duplicated so
    `routes/knowledge.py`'s `GET .../knowledge/sources` (which "adopts
    the agents-list amendment verbatim", phase2-contracts.md §6.1) shares
    the exact same rejection shape `list_agents` below already proved
    out, instead of a second hand-copied `RequestValidationError` that
    could drift from it. See `list_agents`'s inline comment for why this
    is rejected rather than defaulted."""
    if limit is None and offset is not None:
        raise RequestValidationError(
            [
                {
                    "loc": ("query", "limit"),
                    "msg": (
                        "`offset` requires `limit`; without one the response would be "
                        f"unbounded. `limit` may be 1..{max_page_size}."
                    ),
                    "type": "value_error.missing",
                }
            ]
        )


@router.get("/workspaces/{workspace_id}/agents")
async def list_agents(
    workspace_id: uuid.UUID,
    # Additive pagination (spec §6 amendment, TASK pagination fix). `gt=0`/`ge=0`
    # make FastAPI's own request-validation layer reject a nonsense `limit`
    # (0, negative, non-numeric) with 422 — the envelope's validation status —
    # instead of silently dropping it, which is exactly how an unbounded
    # response would sneak back in through the front door.
    limit: Annotated[int | None, Query(gt=0, le=MAX_PAGE_SIZE)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
    membership: MembershipRow = Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    # No pagination params at all -> byte-identical to the pre-fix response:
    # every row, no `total` key. Every caller that exists today sends no
    # params, so this is what makes the change legal against the frozen §6
    # surface without a version bump.
    if limit is None and offset is None:
        agents = await repository.list_agents(workspace_id)
        return {"agents": [_serialize_agent(agent) for agent in agents]}

    # `offset` without `limit` is the ceiling's blind spot: `le=MAX_PAGE_SIZE`
    # constrains a limit that is PRESENT, and never fires when one is absent.
    # Such a request degenerates to "everything from N to the end" while the
    # response still carries `total` and so still reads as paginated — measured
    # before this guard: `?offset=5` against 59 agents returned 54 rows with
    # `total: 59`. Rejecting rather than defaulting a limit in, for the same
    # reason an over-large limit is rejected rather than clamped (DEC-0005-B):
    # a caller handed a bounded page it never asked to be bounded has no way to
    # know it holds a fragment.
    require_limit_when_offset_given(limit, offset)

    agents = await repository.list_agents(workspace_id, limit=limit, offset=offset or 0)
    total = await repository.count_agents(workspace_id)
    return {"agents": [_serialize_agent(agent) for agent in agents], "total": total}


@router.get("/workspaces/{workspace_id}/storage")
async def workspace_storage(
    workspace_id: uuid.UUID,
    membership: MembershipRow = Depends(require_membership("admin")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    """TASK-0011 (`docs/specs/phase2-contracts.md` §12.7 workspace
    scope). `by_agent` is restricted to "agents the caller can read" —
    this codebase has no per-agent membership narrower than the
    workspace-level role `require_membership` already checked, so every
    agent in the workspace is readable to any member who reached this
    handler at all; `list_agents` (unpaginated, every row) is the
    existing helper for that, the same one `GET .../agents` uses with no
    pagination params."""
    agents = await repository.list_agents(workspace_id)
    summary = await repository.workspace_storage_summary(
        workspace_id, readable_agent_ids=[agent.id for agent in agents]
    )
    return {
        "used_bytes": summary.used_bytes,
        "quota_bytes": summary.quota_bytes,
        "finalized_bytes": summary.finalized_bytes,
        "by_agent": [
            {
                "agent_id": str(entry.agent_id),
                "finalized_bytes": entry.finalized_bytes,
                "version_count": entry.version_count,
            }
            for entry in summary.by_agent
        ],
    }


@router.get("/workspaces/{workspace_id}/agents/{agent_id}")
async def get_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    membership: MembershipRow = Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object]]:
    agent = await _require_agent(repository, workspace_id, agent_id)
    return {"agent": _serialize_agent(agent)}


@router.get("/workspaces/{workspace_id}/agents/{agent_id}/config")
async def get_agent_config(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    membership: MembershipRow = Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object] | None]:
    await _require_agent(repository, workspace_id, agent_id)
    # Deliberately the ACTIVE PUBLISHED version, never the draft — this is
    # what "no effect until published" means (spec §4, §6) and what the UI
    # displays. Editing a draft never changes this response.
    active = await repository.get_active_config(workspace_id, agent_id)
    return {"config": _serialize_config_version(active) if active is not None else None}


@router.get("/workspaces/{workspace_id}/agents/{agent_id}/config/draft")
async def get_agent_config_draft(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    settings: Settings = Depends(get_request_settings),
    membership: MembershipRow = Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)
    draft = await repository.get_draft_config(workspace_id, agent_id)
    active = await repository.get_active_config(workspace_id, agent_id)
    # A read must not write (spec §6): this never materializes a draft,
    # even when none exists yet on a freshly created agent.
    defaults = _config_fields(active) if active is not None else _default_config_fields(settings)
    return {
        "config": _serialize_config_version(draft) if draft is not None else None,
        "defaults": defaults,
    }


@router.put("/workspaces/{workspace_id}/agents/{agent_id}/config/draft")
async def put_agent_config_draft(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    body: DraftConfigBody,
    membership: MembershipRow = Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object]]:
    agent = await _require_agent(repository, workspace_id, agent_id)
    if agent.status == "archived":
        raise ConflictError("An archived agent's config cannot be edited; restore it first.")

    draft = await repository.upsert_draft_config(
        workspace_id,
        agent_id,
        instructions=body.instructions,
        model_id=body.model_id,
        temperature=body.temperature,
        guardrails=body.guardrails,
        actor_user_id=membership.user_id,
        reason=body.reason,
        request_id=get_request_id(),
    )
    return {"config": _serialize_config_version(draft)}


@router.post("/workspaces/{workspace_id}/agents/{agent_id}/config/publish")
async def publish_agent_config(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    # Default instance, not a required body (agentic_loop review round 3,
    # FIX C): spec §6's `{reason?}` means the body itself is optional, and
    # a required Pydantic body param 422s a request with no body at all.
    body: PublishBody = PublishBody(),
    membership: MembershipRow = Depends(require_membership("admin")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object]]:
    agent = await _require_agent(repository, workspace_id, agent_id)
    if agent.status == "archived":
        raise ConflictError("An archived agent cannot be published; restore it first.")

    if agent.status == "draft":
        # Only the very first publish is an actual state transition; a
        # republish of an already-published agent leaves `status`
        # unchanged while a new version becomes active (see
        # domain.agents module docstring).
        try:
            apply_transition("draft", "published")
        except AgentTransitionError as exc:  # pragma: no cover - defensive, edges are static
            raise ConflictError(str(exc)) from exc

    # No separate get_draft_config call: publish_draft_config looks up and
    # locks the draft inside its own transaction (agentic_loop review FIX
    # 2 — see its Protocol docstring for the race this closes) and
    # returns None when there is nothing to publish.
    published = await repository.publish_draft_config(
        workspace_id,
        agent_id,
        actor_user_id=membership.user_id,
        reason=body.reason,
        request_id=get_request_id(),
    )
    if published is None:
        raise ConflictError("There is no draft to publish.")
    return {"config": _serialize_config_version(published)}


@router.get("/workspaces/{workspace_id}/agents/{agent_id}/config/versions")
async def list_agent_config_versions(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    membership: MembershipRow = Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, list[dict[str, object]]]:
    await _require_agent(repository, workspace_id, agent_id)
    versions = await repository.list_config_versions(workspace_id, agent_id)
    return {"versions": [_serialize_config_version(v) for v in versions]}


@router.post("/workspaces/{workspace_id}/agents", status_code=201)
async def create_agent(
    workspace_id: uuid.UUID,
    body: CreateAgentBody,
    membership: MembershipRow = Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object]]:
    agent = await repository.create_agent(
        workspace_id,
        name=body.name,
        actor_user_id=membership.user_id,
        reason=body.reason,
        request_id=get_request_id(),
    )
    return {"agent": _serialize_agent(agent)}


@router.patch("/workspaces/{workspace_id}/agents/{agent_id}")
async def update_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    # Default instance, not a required body (agentic_loop review round 3,
    # FIX C): spec §6's `{name?, status?, reason?}` means every field —
    # and the body itself — is optional.
    body: UpdateAgentBody = UpdateAgentBody(),
    membership: MembershipRow = Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object]]:
    agent = await _require_agent(repository, workspace_id, agent_id)

    target_status = body.status
    if target_status is not None:
        # PATCH never sets "published" directly — that state is only
        # reachable through POST .../config/publish (spec §4's "status
        # derives" rule); anything else not one of the four enumerated
        # edges is a 409 too (domain.agents module docstring).
        if target_status not in ("archived", "draft"):
            raise ConflictError(f"Cannot set agent status to {target_status!r} directly.")
        try:
            apply_transition(agent.status, target_status)
        except AgentTransitionError as exc:
            raise ConflictError(str(exc)) from exc

        # Roles gate by production impact, not by verb (spec §3, amended
        # by commit 291e15a): archiving/restoring an agent with
        # active_version_id set has the same impact as publish/unpublish,
        # so it requires admin even though archive/restore sit at editor
        # tier for a never-published agent. The required role isn't
        # knowable until the agent is loaded, so this escalates here
        # rather than through a second static dependency.
        if agent.active_version_id is not None and ROLE_LEVELS[membership.role] < ROLE_LEVELS["admin"]:
            raise ForbiddenError(f"Role {membership.role!r} cannot archive or restore a published agent.")

        new_status = (
            derive_status(agent.active_version_id, archived=False) if target_status == "draft" else "archived"
        )
        action = "agent.restore" if target_status == "draft" else "agent.archive"
        # expected_current_status=agent.status: the repository re-reads
        # and locks the agent row itself and refuses (returns None) if it
        # no longer matches — this route's own `agent` came from a
        # separate, earlier read that can be stale by the time the
        # mutation's transaction runs (agentic_loop review round 3, FIX
        # A — see the Protocol docstring for the resurrection this
        # closes).
        agent_after_status = await repository.set_agent_status(
            workspace_id,
            agent_id,
            expected_current_status=agent.status,
            new_status=new_status,
            action=action,
            actor_user_id=membership.user_id,
            reason=body.reason,
            request_id=get_request_id(),
        )
        if agent_after_status is None:
            raise ConflictError("Agent state changed concurrently; reload and try again.")
        agent = agent_after_status

    if body.name is not None:
        agent = await repository.rename_agent(
            workspace_id,
            agent_id,
            name=body.name,
            actor_user_id=membership.user_id,
            reason=body.reason,
            request_id=get_request_id(),
        )

    return {"agent": _serialize_agent(agent)}


@router.post("/workspaces/{workspace_id}/agents/{agent_id}/duplicate", status_code=201)
async def duplicate_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    # Default instance, not a required body (agentic_loop review round 3,
    # FIX C): spec §6's `{name?, reason?}` means the body is optional.
    body: DuplicateAgentBody = DuplicateAgentBody(),
    membership: MembershipRow = Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, dict[str, object]]:
    await _require_agent(repository, workspace_id, agent_id)
    agent = await repository.duplicate_agent(
        workspace_id,
        agent_id,
        name=body.name,
        actor_user_id=membership.user_id,
        reason=body.reason,
        request_id=get_request_id(),
    )
    return {"agent": _serialize_agent(agent)}


# TASK-0015 (contracts §15.6): `POST .../knowledge/sync` lives in its own
# module (`routes/knowledge_sync.py`) and is mounted here rather than in
# `api/main.py`, per that module's docstring. The include is at the BOTTOM
# of this file on purpose: `knowledge_sync` imports `_require_agent` from
# here, so importing it any earlier would reach into a half-initialised
# `routes.v1` and fail. `routes/knowledge.py` dodges the same cycle by
# being mounted from `api/main.py` instead; either placement works, and
# this one keeps the mount next to the router it extends.
from enterprise_support_agent.api.routes import knowledge_sync as _knowledge_sync  # noqa: E402

router.include_router(_knowledge_sync.router)
