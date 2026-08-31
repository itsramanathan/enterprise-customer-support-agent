"""FastAPI application factory. This is an inbound adapter (BLUEPRINT.md
Clean Architecture boundary): it wires transport concerns — routing,
CORS, request ids, error envelopes — and defers to the existing
ports/orchestrator for any business logic once a phase needs one. Phase 0
introduces no business routes, so nothing here calls into
`enterprise_support_agent.orchestrator` yet.

TASK-0004 prerequisite (phase2-contracts.md §9): owns the one
lifespan-managed `asyncpg.Pool` the process uses — created here, on
`app.state.pool`, and injected into `AsyncpgWorkspaceAgentRepository`
via `api/tenancy.py`'s `get_repository_for_tenancy` (which reads it off
`request.app.state.pool`) and into `routes/health.py`'s readiness check
the same way. Bounds come from `Settings` (`DATABASE_POOL_MIN_SIZE`/
`DATABASE_POOL_MAX_SIZE`, `api/config.py`), never a literal here; the
default (`min_size=0`) exists because pool CREATION must never touch the
network — liveness (`/health`) must never depend on anything external
(module docstring, Phase 0 spec), and `create_app()` itself must stay safe to
call offline (most of `tests/api/` constructs an app with a fake
repository and never runs the lifespan at all). The FIRST real
`pool.acquire()` call is where a DB-down failure actually surfaces —
exactly the readiness check's job, and each repository method's `finally:
await self.pool.release(...)`.

Deliberately NOT a process-wide cache keyed by DSN: pool objects are
bound to the event loop that created them, and this app can be built
fresh inside more than one `asyncio.run()` (most of this test suite runs
`def test_...(): asyncio.run(...)` per test, per `tests/api/conftest.py`'s
module docstring). A pool surviving past the loop that created it would
raise on next use, not silently misbehave, but a fresh pool per
`create_app()`/lifespan cycle sidesteps the whole hazard rather than
managing it."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
    select_embedding_provider,
)
from enterprise_support_agent.adapters.platform.identity import select_identity_provider
from enterprise_support_agent.api.config import Settings, get_settings
from enterprise_support_agent.api.errors import install_error_handlers
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.api.request_context import RequestIdMiddleware
from enterprise_support_agent.api.routes import auth as auth_routes
from enterprise_support_agent.api.routes import (
    health,
    knowledge,
    knowledge_bulk,
    knowledge_sync,
    v1,
)

# P2-037 follow-up (TASK-0008): configured once, at import time — not
# inside create_app() itself, which the test suite calls per-test (see
# logging_config.py's module docstring for why that distinction matters).
# Both `uvicorn enterprise_support_agent.api.main:app` (docker/app.Dockerfile's
# CMD) and every test that imports this module go through this same line.
configure_logging()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Bounds come from Settings (TASK-0004 follow-up), never a literal here
    # — see config.py's DATABASE_POOL_MIN_SIZE/MAX_SIZE docs. The default
    # (0) still means pool construction must not touch the network, only
    # the first real acquire() does (see module docstring above).
    app.state.pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
    )
    # TASK-0011 (§12.2/§12.8): constructed here, not eagerly in
    # `create_app()`, for the same reason the pool is — `LocalBlobStore.
    # __init__` touches the filesystem (`os.makedirs` under
    # `KNOWLEDGE_BLOB_ROOT`), and `create_app()` itself must stay safe to
    # call offline (most of `tests/api/` builds an app with a fake
    # repository and never runs this lifespan at all; those tests
    # override `routes/knowledge.py::get_blob_store` with their own
    # `LocalBlobStore` under `tmp_path` instead, exactly like `pool`/
    # `get_repository_for_tenancy` above).
    app.state.blob_store = LocalBlobStore(settings.knowledge_blob_root)
    try:
        yield
    finally:
        await app.state.pool.close()


def create_app(settings: Settings | None = None, *, now: Callable[[], object] | None = None) -> FastAPI:
    """`now` (TASK-0011 (c) fix, 2026-08-29): the ONE clock seam every
    session-verifying request shares. Stored as `app.state.now` and read
    by `api/tenancy.py::require_session`, which passes it straight
    through to `auth.verify_session`'s own `now` parameter (already
    accepted there; `auth.issue_session` accepts the identical
    parameter). `None` (the default, every real deployment) means "real
    wall clock" — `auth.py::_now_epoch(None)` -> `time.time()`, unchanged
    production behavior.

    This closes the class of bug a pinned-`NOW` test fixture kept
    re-introducing: a test that calls `auth.issue_session(...,
    now=lambda: NOW)` to build a cookie, then drives the real route stack
    through `TestClient`, was handing the ISSUER a fixed calendar date
    while the VERIFIER (`require_session`, called with no `now=`
    override) always checked against real wall-clock time — two
    independently "agreeing" clocks that stopped agreeing the instant
    real time crossed `NOW + SESSION_TTL_SECONDS` (7 days), with no
    code change involved. A test that wants a pinned, deterministic
    clock now builds the app with `create_app(SETTINGS, now=lambda:
    NOW)` — the SAME `now` then flows through issuance (the test's own
    `auth.issue_session(..., now=lambda: NOW)` call) AND verification
    (via `app.state.now`), so they can never drift apart again, no
    matter how much real time elapses between when the fixture was
    written and when the suite runs."""
    settings = settings or get_settings()

    # Fails closed rather than starting: in production the seeded
    # IdentityProvider stub must never be reachable (spec §2).
    identity_provider = select_identity_provider(settings)
    # TASK-0004 c1 (phase2-contracts.md §3): same fail-closed shape as
    # select_identity_provider above — an unset/unrecognized
    # KNOWLEDGE_EMBEDDING_PROVIDER refuses to start rather than silently
    # running without one. See api/config.py's module docstring for why
    # the field itself defaults to "deterministic".
    embedding_provider = select_embedding_provider(settings)

    app = FastAPI(title="Enterprise Customer Support Agent API", version="0.1.0", lifespan=_lifespan)
    app.state.settings = settings
    app.state.identity_provider = identity_provider
    app.state.embedding_provider = embedding_provider
    app.state.now = now

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)

    install_error_handlers(app)

    app.include_router(health.router)
    app.include_router(auth_routes.router)
    app.include_router(v1.router)
    app.include_router(knowledge.router)
    # TASK-0015 (§15.6): `POST .../knowledge/sync`. Mounted HERE, on the
    # app, exactly like `knowledge.router` and for the same two reasons:
    # both modules import helpers out of `routes/v1.py`, so including
    # them from inside v1 would close an import cycle, and a router
    # mounted into another router does not end up carrying the parent's
    # `/api/v1` prefix on the route object the invariants enumerate.
    app.include_router(knowledge_sync.router)
    # TASK-0016 (§16.4/§16.5): `POST .../sources/{sid}/enable` and
    # `POST .../sources:bulk`. Mounted here for the two reasons above,
    # unchanged — `knowledge_bulk.py` imports `_require_agent` from
    # `routes/v1.py` and `_serialize_source` from `routes/knowledge.py`, so
    # including it from inside v1 would close an import cycle, and the
    # prefix-on-the-route-object problem is the same one.
    app.include_router(knowledge_bulk.router)

    return app


app = create_app()
