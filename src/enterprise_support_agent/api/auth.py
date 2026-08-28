"""Backend-issued and backend-verified session (spec §1, INV-SEC-0001,
EXP-0001). The backend owns identity now — it is not trusting an identity
header from Next.js (see spec §0). Cookie shape is unchanged from
`frontend/src/lib/auth/session.ts` so the cookie name and encoding stay
stable across the boundary:

    ecsa_session = <base64url(payload_json)>.<base64url(HMAC-SHA256(payload, SESSION_SECRET))>

`payload` is the base64url-encoded JSON *string itself* that gets signed
(not the re-serialized dict), matching the frontend's `sign(payload, secret)`
call where `payload` is already the encoded segment.
"""
from __future__ import annotations

import base64
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from hashlib import sha256
from typing import Callable

from enterprise_support_agent.api.config import Settings

SESSION_COOKIE = "ecsa_session"
MIN_SECRET_LENGTH = 32
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days


class SessionSecretMissingError(Exception):
    """Raised by `issue_session` when SESSION_SECRET is missing or under
    the minimum length. Never fall back to an unsigned or default secret."""


@dataclass(frozen=True)
class Session:
    user_id: uuid.UUID
    email: str
    issued_at: int
    expires_at: int


def _get_secret(settings: Settings) -> str | None:
    secret = settings.session_secret
    if not secret or len(secret) < MIN_SECRET_LENGTH:
        return None
    return secret


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _encode_payload(payload: dict[str, object]) -> str:
    return _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))


def _sign(payload: str, secret: str) -> str:
    return _b64url_encode(hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), sha256).digest())


def issue_session(
    *,
    user_id: uuid.UUID,
    email: str,
    settings: Settings,
    now: Callable[[], "object"] | None = None,
) -> str:
    """Returns a signed `ecsa_session` cookie value. Raises
    `SessionSecretMissingError` (never issues unsigned) when SESSION_SECRET
    is missing or under 32 chars."""
    secret = _get_secret(settings)
    if secret is None:
        raise SessionSecretMissingError(
            "Refusing to issue a session: SESSION_SECRET is missing or under "
            f"{MIN_SECRET_LENGTH} chars."
        )

    issued_at = int(_now_epoch(now))
    expires_at = issued_at + SESSION_TTL_SECONDS
    payload = _encode_payload(
        {
            "user_id": str(user_id),
            "email": email,
            "issued_at": issued_at,
            "expires_at": expires_at,
        }
    )
    return f"{payload}.{_sign(payload, secret)}"


def verify_session(raw: str, *, settings: Settings, now: Callable[[], "object"] | None = None) -> Session | None:
    """Verifies a raw cookie value. Returns None (never raises, never a
    500) for any of: missing/short secret, no signature, tampered payload,
    length-mismatched signature, expired session, or malformed payload."""
    secret = _get_secret(settings)
    if secret is None:
        return None

    separator_index = raw.rfind(".")
    if separator_index == -1:
        return None
    payload = raw[:separator_index]
    signature = raw[separator_index + 1 :]

    expected = _sign(payload, secret).encode("ascii")
    actual = signature.encode("ascii")
    if len(expected) != len(actual):
        return None
    if not hmac.compare_digest(expected, actual):
        return None

    try:
        parsed = json.loads(_b64url_decode(payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None

    if not _is_session_payload(parsed):
        return None

    # `_is_session_payload` only checks that `user_id` is a `str` — it does
    # not (and should not; that's `uuid.UUID`'s job) validate it parses as
    # one. A validly-signed cookie can still carry a payload whose user_id
    # is not a UUID (a forged/corrupted client, a future payload shape
    # change, ...), and `uuid.UUID(...)` raises `ValueError` on anything
    # that isn't. This must fail closed exactly like every other malformed
    # shape above — 401 `unauthenticated`, never an uncaught exception that
    # surfaces as a 500 (TASK-0004 prerequisite; every new knowledge route
    # sits behind `require_session`).
    try:
        session = Session(
            user_id=uuid.UUID(parsed["user_id"]),
            email=parsed["email"],
            issued_at=parsed["issued_at"],
            expires_at=parsed["expires_at"],
        )
    except ValueError:
        return None
    if session.expires_at <= _now_epoch(now):
        return None
    return session


def _is_session_payload(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    return (
        isinstance(value.get("user_id"), str)
        and isinstance(value.get("email"), str)
        and isinstance(value.get("issued_at"), int)
        and isinstance(value.get("expires_at"), int)
    )


def _now_epoch(now: Callable[[], "object"] | None) -> float:
    if now is None:
        return time.time()
    value = now()
    # Accept either a `datetime` (tests pass a fixed `datetime`) or a raw epoch number.
    timestamp = getattr(value, "timestamp", None)
    if callable(timestamp):
        return timestamp()
    return float(value)  # type: ignore[arg-type]
