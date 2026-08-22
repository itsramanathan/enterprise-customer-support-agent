"""FastAPI application factory. This is an inbound adapter (BLUEPRINT.md
Clean Architecture boundary): it wires transport concerns — routing,
CORS, request ids, error envelopes — and defers to the existing
ports/orchestrator for any business logic once a phase needs one. Phase 0
introduces no business routes, so nothing here calls into
`enterprise_support_agent.orchestrator` yet.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from enterprise_support_agent.adapters.platform.identity import select_identity_provider
from enterprise_support_agent.api.config import Settings, get_settings
from enterprise_support_agent.api.errors import install_error_handlers
from enterprise_support_agent.api.request_context import RequestIdMiddleware
from enterprise_support_agent.api.routes import auth as auth_routes
from enterprise_support_agent.api.routes import health, v1


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    # Fails closed rather than starting: in production the seeded
    # IdentityProvider stub must never be reachable (spec §2).
    identity_provider = select_identity_provider(settings)

    app = FastAPI(title="Enterprise Customer Support Agent API", version="0.1.0")
    app.state.settings = settings
    app.state.identity_provider = identity_provider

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

    return app


app = create_app()
