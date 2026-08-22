"""Typed environment-variable contract for the application API (Phase 0,
`.harness/product_build_memory.md` §6). Every value the process needs comes
through `Settings`; nothing reads `os.environ` anywhere else in `api/`.

Env vars:
  ENVIRONMENT             development | test | staging | production (default: development)
  DATABASE_URL            Plain PostgreSQL DSN, e.g. postgresql://user:pass@host:5432/db
                           (default matches docker-compose.yml's postgres service:
                           postgresql://support_agent:support_agent_dev_only@localhost:5432/support_agent)
  REDIS_URL               Redis DSN, e.g. redis://host:6379/0 (default: redis://localhost:6379/0)
  CORS_ALLOWED_ORIGINS    Comma-separated origins (default: http://localhost:3000,http://localhost:5173)
  SESSION_SECRET          HMAC-SHA256 signing secret for `ecsa_session` (spec §1), minimum 32
                           chars. Missing or short => session issue/verify both refuse (fail
                           closed, INV-SEC-0001). No default: this must be set explicitly.
  DEFAULT_AGENT_MODEL_ID   Model id an agent's config draft/defaults fall back to when nothing
                           has been chosen yet (spec §6). No fallback literal in source, same
                           fail-closed discipline as SESSION_SECRET: unset => draft
                           materialization and the `defaults` payload refuse rather than
                           substitute a guess. Value must be a model id from
                           ClaudeReference/model-routing.md.

No other model identifiers live here: Phase 0 makes no model calls, so there
is nothing else to route through config yet. When a phase adds one, it
resolves the model id through this module — never a string literal at the
call site.
"""
from __future__ import annotations

from enum import Enum
from functools import lru_cache

from fastapi import Request
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(str, Enum):
    development = "development"
    test = "test"
    staging = "staging"
    production = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Environment = Environment.development
    database_url: str = "postgresql://support_agent:support_agent_dev_only@localhost:5432/support_agent"
    redis_url: str = "redis://localhost:6379/0"
    cors_allowed_origins_raw: str = Field(
        default="http://localhost:3000,http://localhost:5173",
        validation_alias="CORS_ALLOWED_ORIGINS",
    )
    session_secret: str | None = None
    # No explicit alias needed: pydantic-settings already derives the env
    # var name DEFAULT_AGENT_MODEL_ID by uppercasing the field name, same
    # as session_secret/SESSION_SECRET. An explicit validation_alias here
    # would (as it briefly did) make the field unsettable by its own
    # keyword in tests, since extra="ignore" swallows the mismatch silently.
    default_agent_model_id: str | None = None

    @property
    def cors_allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins_raw.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings singleton. Tests construct `Settings(...)`
    directly instead of mutating the environment and calling this."""
    return Settings()


def get_request_settings(request: Request) -> Settings:
    """The `Settings` instance `create_app` was actually built with
    (`app.state.settings`), rather than the process-wide `get_settings()`
    singleton. Request handlers that need to agree with `create_app`'s
    identity-provider/session-secret choices (e.g. a test passing a
    `Settings(...)` explicitly) must depend on this, not `get_settings`,
    or they'll silently read a different (real-env) `Settings` instance."""
    return request.app.state.settings  # type: ignore[no-any-return]
