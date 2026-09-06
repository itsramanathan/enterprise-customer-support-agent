"""`require_membership` (spec §3): the FastAPI dependency every
workspace-scoped route hangs off of. `workspace_id` in the path is a
**claim to be checked against membership**, never a fact (spec §0) — this
is the one place that check happens.

Non-membership is always 404, identical in shape to an unknown workspace
(never 403 — that would be a workspace-enumeration oracle). No session at
all is 401. A real member below the route's required role is 403/forbidden
(spec gap: §3 defines only the non-membership case; a member already knows
the workspace exists, so 403 tells an attacker nothing a 404 wouldn't
already have hidden from them, per the same reasoning §3 gives for the
non-membership case).
"""
from __future__ import annotations

import uuid

from fastapi import Depends, Request

from enterprise_support_agent.api.config import Settings, get_request_settings
from enterprise_support_agent.api.errors import ForbiddenError, NotFoundError, UnauthenticatedError
from enterprise_support_agent.api.repository import (
    AsyncpgWorkspaceAgentRepository,
    MembershipRow,
    WorkspaceAgentRepository,
)

ROLE_LEVELS = {"viewer": 0, "editor": 1, "admin": 2, "owner": 3}


def get_repository_for_tenancy(request: Request) -> WorkspaceAgentRepository:
    """`request.app.state.pool` (TASK-0004 prerequisite): the lifespan-
    managed pool `api/main.py`'s `_lifespan` creates, not a fresh
    connection per call. `request.app`, not `get_settings()`'s
    process-wide singleton, so this always agrees with whichever
    `Settings`/pool `create_app()` was actually built with — the same
    reasoning `get_request_settings` documents for `Settings` itself."""
    return AsyncpgWorkspaceAgentRepository(pool=request.app.state.pool)


def require_session(request: Request, settings: Settings):  # type: ignore[no-untyped-def]
    """Verifies the `ecsa_session` cookie and returns the `Session`, or
    raises `UnauthenticatedError` (401) if there is none / it's invalid /
    it's expired. Shared by `require_membership` and any route (like
    `GET /workspaces`) that only needs "who is this", not a workspace
    membership check."""
    from enterprise_support_agent.api import auth

    raw_cookie = request.cookies.get(auth.SESSION_COOKIE)
    # TASK-0011 (c) fix (2026-08-29): `request.app.state.now` is the ONE
    # clock seam `api/main.py::create_app`'s `now` parameter feeds — a
    # test that pins a fixed `NOW` for `auth.issue_session` and builds
    # its app with `create_app(SETTINGS, now=lambda: NOW)` gets that same
    # clock here, so issuance and verification can never independently
    # drift apart the way they did when this call passed no `now=` at
    # all (verification silently defaulting to real wall-clock time
    # while a pinned issuer stayed frozen in the calendar). `None` (every
    # real deployment) means "real wall clock", unchanged.
    # `getattr(..., default=None)`, not direct attribute access: a handful
    # of tests wire `require_membership` onto a bare `FastAPI()` app built
    # without going through `create_app` (they only need the tenancy
    # dependency, not the whole app factory) — `app.state.now` is simply
    # absent there, and absent must mean the same "real wall clock" `None`
    # already means everywhere else, not a 500.
    now = getattr(request.app.state, "now", None)
    session = auth.verify_session(raw_cookie, settings=settings, now=now) if raw_cookie else None
    if session is None:
        raise UnauthenticatedError("Authentication is required.")
    return session


def require_membership(role_at_least: str = "viewer"):  # type: ignore[no-untyped-def]
    required_level = ROLE_LEVELS[role_at_least]

    async def dependency(
        workspace_id: uuid.UUID,
        request: Request,
        settings: Settings = Depends(get_request_settings),
        repository: WorkspaceAgentRepository = Depends(get_repository_for_tenancy),
    ) -> MembershipRow:
        session = require_session(request, settings)

        membership = await repository.get_membership(workspace_id, session.user_id)
        if membership is None:
            # Deliberately the same error, same message shape, as an
            # unknown workspace_id — see module docstring.
            raise NotFoundError(f"Workspace {workspace_id} was not found.")

        if ROLE_LEVELS[membership.role] < required_level:
            raise ForbiddenError(f"Role {membership.role!r} cannot perform this action.")

        return membership

    return dependency
