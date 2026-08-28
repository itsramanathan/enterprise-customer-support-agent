"""Development-only seed: a demo workspace/agent the demo user owns, plus
a second workspace/agent they are deliberately NOT a member of. Establishes
the `workspace_id`/`agent_id` tenancy convention (§5) and, since slice 1
added auth/tenancy, the identity/membership rows that convention now
depends on end-to-end.

`SeededIdentityProvider` (adapters/platform/identity.py) authenticates
`demo@acme.com` to a fixed user id; this seed inserts that EXACT id
(imported, never retyped — two literals that must agree will drift) as a
`users` row and as an `owner` of the demo workspace, so login isn't a dead
end: without this, /auth/me returns no workspaces and every
workspace-scoped route 404s (require_membership correctly finds no
membership), even though the cookie is validly signed.

The second workspace/agent exist purely so e2e (INV-QA-0001) has a real
cross-tenant target to prove the 404 fail-closed path against — the demo
user must never be a member of it. Nothing here publishes a config
version: "nothing published yet" is the more useful demo starting state
and matches what GET .../config already returns for a fresh agent.

The environment check runs before any connection is opened, so refusal
never depends on database reachability and is safe to test offline.

TASK-0004 prerequisite: uses its OWN short-lived `asyncpg.Pool`
(`min_size=1, max_size=1`), created and closed within this one
`run_seed` call, rather than the app's lifespan-managed pool
(`api/main.py`) — this is a standalone dev script invoked outside any
running app process (`python -m enterprise_support_agent.api.seed`),
so there is no app lifespan to share. `min_size=1` (not 0, unlike the
app pool): this script always intends to touch the database immediately,
so there's no offline-safety reason to defer the connection the way the
app's liveness probe needs to.
"""
from __future__ import annotations

import asyncio
import uuid

import asyncpg

from enterprise_support_agent.adapters.platform.identity import DEFAULT_SEEDED_USERS
from enterprise_support_agent.api.config import Environment, Settings, get_settings

DEMO_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEMO_WORKSPACE_NAME = "Demo Workspace"
DEMO_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
DEMO_AGENT_NAME = "Demo Agent"

DEMO_USER_EMAIL = "demo@acme.com"
DEMO_MEMBERSHIP_ID = uuid.UUID("00000000-0000-0000-0000-000000000005")

# TASK-0004 group (f): a VIEWER member of the demo workspace — every seeded
# identity before this was `owner`. Needed for the browser-level
# role-variant journey (viewer sees the data-sources page read-only; a
# direct POST from a viewer session gets 403). Deliberately a member of
# the DEMO workspace only, never OTHER_WORKSPACE_ID — the cross-tenant
# 404 path is what OTHER_* already exists to prove.
VIEWER_USER_EMAIL = "viewer@acme.com"
VIEWER_MEMBERSHIP_ID = uuid.UUID("00000000-0000-0000-0000-000000000006")

OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")
OTHER_WORKSPACE_NAME = "Other Workspace"
OTHER_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000004")
OTHER_AGENT_NAME = "Other Agent"


class SeedRefusedError(Exception):
    """Raised when the seed is invoked outside a development environment."""


async def run_seed(settings: Settings) -> None:
    if settings.environment is not Environment.development:
        raise SeedRefusedError(
            f"Refusing to seed: ENVIRONMENT={settings.environment.value!r}, not 'development'."
        )

    # 1/1 stays a literal here, not Settings.database_pool_*: this is a
    # standalone dev script with a deliberately bounded, single-connection
    # footprint, independent of whatever the app's own pool is sized to —
    # see tests/invariants/test_pool_size_config_boundary.py's explicit
    # allowlist for this exact call site and why.
    pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=1)
    connection = await pool.acquire()
    try:
        await connection.execute(
            """
            INSERT INTO workspaces (id, name)
            VALUES ($1, $2)
            ON CONFLICT (id) DO NOTHING
            """,
            DEMO_WORKSPACE_ID,
            DEMO_WORKSPACE_NAME,
        )
        await connection.execute(
            """
            INSERT INTO agents (id, workspace_id, name)
            VALUES ($1, $2, $3)
            ON CONFLICT (id) DO NOTHING
            """,
            DEMO_AGENT_ID,
            DEMO_WORKSPACE_ID,
            DEMO_AGENT_NAME,
        )

        demo_user_id = DEFAULT_SEEDED_USERS[DEMO_USER_EMAIL]
        await connection.execute(
            """
            INSERT INTO users (id, email)
            VALUES ($1, $2)
            ON CONFLICT (id) DO NOTHING
            """,
            demo_user_id,
            DEMO_USER_EMAIL,
        )
        await connection.execute(
            """
            INSERT INTO workspace_memberships (id, workspace_id, user_id, role)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (workspace_id, user_id) DO NOTHING
            """,
            DEMO_MEMBERSHIP_ID,
            DEMO_WORKSPACE_ID,
            demo_user_id,
            "owner",
        )

        viewer_user_id = DEFAULT_SEEDED_USERS[VIEWER_USER_EMAIL]
        await connection.execute(
            """
            INSERT INTO users (id, email)
            VALUES ($1, $2)
            ON CONFLICT (id) DO NOTHING
            """,
            viewer_user_id,
            VIEWER_USER_EMAIL,
        )
        await connection.execute(
            """
            INSERT INTO workspace_memberships (id, workspace_id, user_id, role)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (workspace_id, user_id) DO NOTHING
            """,
            VIEWER_MEMBERSHIP_ID,
            DEMO_WORKSPACE_ID,
            viewer_user_id,
            "viewer",
        )

        # Cross-tenant target: the demo user is deliberately NOT a member
        # of this one (spec §8 / INV-QA-0001).
        await connection.execute(
            """
            INSERT INTO workspaces (id, name)
            VALUES ($1, $2)
            ON CONFLICT (id) DO NOTHING
            """,
            OTHER_WORKSPACE_ID,
            OTHER_WORKSPACE_NAME,
        )
        await connection.execute(
            """
            INSERT INTO agents (id, workspace_id, name)
            VALUES ($1, $2, $3)
            ON CONFLICT (id) DO NOTHING
            """,
            OTHER_AGENT_ID,
            OTHER_WORKSPACE_ID,
            OTHER_AGENT_NAME,
        )
    finally:
        await pool.release(connection)
        await pool.close()


def main() -> None:
    asyncio.run(run_seed(get_settings()))


if __name__ == "__main__":
    main()
