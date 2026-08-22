"""Development-only seed: one demo workspace, one demo agent. Establishes
the `workspace_id`/`agent_id` tenancy convention (§5) that Phase 1's
lifecycle logic will build on, without pre-building that lifecycle here.

The environment check runs before any connection is opened, so refusal
never depends on database reachability and is safe to test offline.
"""
from __future__ import annotations

import asyncio
import uuid

import asyncpg

from enterprise_support_agent.api.config import Environment, Settings, get_settings

DEMO_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEMO_WORKSPACE_NAME = "Demo Workspace"
DEMO_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
DEMO_AGENT_NAME = "Demo Agent"


class SeedRefusedError(Exception):
    """Raised when the seed is invoked outside a development environment."""


async def run_seed(settings: Settings) -> None:
    if settings.environment is not Environment.development:
        raise SeedRefusedError(
            f"Refusing to seed: ENVIRONMENT={settings.environment.value!r}, not 'development'."
        )

    connection = await asyncpg.connect(settings.database_url)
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
    finally:
        await connection.close()


def main() -> None:
    asyncio.run(run_seed(get_settings()))


if __name__ == "__main__":
    main()
