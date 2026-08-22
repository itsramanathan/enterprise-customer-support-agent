"""`/api/v1/auth/*` (spec §6). Login authenticates via `IdentityProvider`
and issues the signed session cookie (spec §1); logout clears it; `/me`
returns the same body shape as login so the frontend can treat them
identically. The backend owns identity end-to-end (spec §0) — nothing
here trusts an identity header from Next.js.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, Response

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings, get_request_settings
from enterprise_support_agent.api.errors import UnauthenticatedError
from enterprise_support_agent.api.repository import WorkspaceAgentRepository
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy, require_session
from enterprise_support_agent.ports.identity_provider import IdentityProvider

router = APIRouter(prefix="/api/v1/auth")


def get_identity_provider(request: Request) -> IdentityProvider:
    provider = getattr(request.app.state, "identity_provider", None)
    if provider is None:  # pragma: no cover - defensive; create_app always sets this
        raise RuntimeError("No IdentityProvider configured on app.state.")
    return provider  # type: ignore[no-any-return]


async def _body_for(*, user_id: uuid.UUID, email: str, repository: WorkspaceAgentRepository) -> dict[str, object]:
    memberships = await repository.list_memberships_for_user(user_id)
    return {
        "user": {"id": str(user_id), "email": email},
        "workspaces": [
            {"id": str(m.workspace_id), "name": m.workspace_name, "role": m.role} for m in memberships
        ],
    }


@router.post("/login")
async def login(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_request_settings),
    identity_provider: IdentityProvider = Depends(get_identity_provider),
    repository: WorkspaceAgentRepository = Depends(get_repository_for_tenancy),
) -> dict[str, object]:
    payload = await request.json()
    email = payload.get("email", "")
    secret = payload.get("secret")

    user = identity_provider.authenticate(email=email, secret=secret)
    if user is None:
        raise UnauthenticatedError("Invalid credentials.")

    cookie_value = auth.issue_session(user_id=user.id, email=user.email, settings=settings)
    is_secure = settings.environment.value != "development"
    response.set_cookie(
        auth.SESSION_COOKIE,
        cookie_value,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=auth.SESSION_TTL_SECONDS,
    )

    return await _body_for(user_id=user.id, email=user.email, repository=repository)


@router.post("/logout", status_code=204)
async def logout(response: Response) -> None:
    response.delete_cookie(auth.SESSION_COOKIE)


@router.get("/me")
async def me(
    request: Request,
    settings: Settings = Depends(get_request_settings),
    repository: WorkspaceAgentRepository = Depends(get_repository_for_tenancy),
) -> dict[str, object]:
    session = require_session(request, settings)
    return await _body_for(user_id=session.user_id, email=session.email, repository=repository)
