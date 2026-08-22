"""The `/api/v1` mount point (Phase 0 gap register item 3: "Application
API — versioned HTTP/realtime boundary"). Beyond the version root, this
carries exactly the read-only agent endpoints the dashboard shell needs
to render something real for the seeded demo workspace/agent — list,
detail, and config. Everything mutating (create/rename/duplicate/archive,
RBAC, real `AgentConfigVersion` persistence) is Phase 1's; the config
endpoint always answers `{"config": null}` because nothing can be
published yet.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request

from enterprise_support_agent.api.config import Settings, get_request_settings
from enterprise_support_agent.api.errors import NotFoundError
from enterprise_support_agent.api.repository import (
    AgentRow,
    MembershipRow,
    WorkspaceAgentRepository,
)
from enterprise_support_agent.api.tenancy import (
    get_repository_for_tenancy as get_repository,
)
from enterprise_support_agent.api.tenancy import require_membership, require_session

router = APIRouter(prefix="/api/v1")


def _serialize_agent(agent: AgentRow) -> dict[str, object]:
    return {
        "id": str(agent.id),
        "workspace_id": str(agent.workspace_id),
        "name": agent.name,
        "status": agent.status,
        "created_at": agent.created_at.isoformat(),
        "updated_at": agent.updated_at.isoformat(),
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


@router.get("/workspaces/{workspace_id}/agents")
async def list_agents(
    workspace_id: uuid.UUID,
    membership: MembershipRow = Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, list[dict[str, object]]]:
    agents = await repository.list_agents(workspace_id)
    return {"agents": [_serialize_agent(agent) for agent in agents]}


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
) -> dict[str, None]:
    await _require_agent(repository, workspace_id, agent_id)
    # Phase 1 owns AgentConfigVersion persistence; no version can exist
    # yet, so a found agent always means "reachable, nothing published"
    # rather than a failure.
    return {"config": None}
