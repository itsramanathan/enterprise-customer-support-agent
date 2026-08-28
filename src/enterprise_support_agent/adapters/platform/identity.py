"""Identity provider adapters (spec §2). `SeededIdentityProvider` is the
only implementation this phase ships — it reads a fixed dev/test seed set,
offline, no network. There is no production-grade `IdentityProvider` yet,
so `select_identity_provider` refuses to start the app in production
rather than silently falling back to the seeded stub (same fail-closed
discipline as the session-secret rule in `api/auth.py`).
"""
from __future__ import annotations

import uuid

from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.ports.identity_provider import IdentityProvider, UserRecord

# The Phase 0 seed's demo workspace has no users yet; this is the one
# account slice 1 ships so `/auth/login` has something to authenticate
# against in development without a real credential backend.
DEFAULT_SEEDED_USERS: dict[str, uuid.UUID] = {
    "demo@acme.com": uuid.UUID("00000000-0000-0000-0000-0000000000aa"),
    # TASK-0004 group (f): a VIEWER member of the demo workspace, seeded so
    # the browser-level role-variant journey (a viewer cannot see or reach
    # mutating knowledge-source controls) has a real second identity to
    # sign in as, distinct from the demo user who is `owner` everywhere.
    "viewer@acme.com": uuid.UUID("00000000-0000-0000-0000-0000000000bb"),
}


class ProductionIdentityProviderUnavailableError(RuntimeError):
    """Raised when the app would otherwise start in production with the
    seeded stub as its only IdentityProvider. There is no real identity
    backend to fall back to yet, so refusing to start is the fail-closed
    choice, not silently authenticating against fake users."""


class SeededIdentityProvider:
    """Dev/test-only `IdentityProvider`: matches by email against a fixed
    seed dict. `secret` is accepted but ignored — this stub never checks
    a password, it only exists to give the session-issuing flow something
    to call before a real credential backend exists."""

    def __init__(self, *, seeded_users: dict[str, uuid.UUID] | None = None) -> None:
        self._seeded_users = seeded_users if seeded_users is not None else dict(DEFAULT_SEEDED_USERS)

    def authenticate(self, *, email: str, secret: str | None) -> UserRecord | None:
        user_id = self._seeded_users.get(email)
        if user_id is None:
            return None
        return UserRecord(id=user_id, email=email)


def select_identity_provider(settings: Settings) -> IdentityProvider:
    """Resolves the `IdentityProvider` for this process. Raises
    `ProductionIdentityProviderUnavailableError` in production: the only
    implementation this phase has is the seeded stub, and it must never
    be reachable outside development/test."""
    if settings.environment is Environment.production:
        raise ProductionIdentityProviderUnavailableError(
            "Refusing to start: ENVIRONMENT=production has no real IdentityProvider "
            "configured, and the seeded stub must never run in production."
        )
    return SeededIdentityProvider()
