"""Backend session issue/verify (spec §1, INV-SEC-0001, EXP-0001). Mirrors
`frontend/src/lib/auth/session.ts`'s encoding exactly (same cookie name,
same base64url(JSON) payload, same HMAC-SHA256-over-the-payload-string
signature) so the cookie format stays stable across the Next.js/FastAPI
boundary. Offline: no network, no database."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings

VALID_SECRET = "a" * 32
USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)


def _settings(*, secret: str | None = VALID_SECRET) -> Settings:
    kwargs = {} if secret is None else {"session_secret": secret}
    return Settings(**kwargs)


def test_round_trips_a_correctly_signed_cookie() -> None:
    settings = _settings()

    cookie = auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=settings, now=lambda: NOW)
    session = auth.verify_session(cookie, settings=settings, now=lambda: NOW)

    assert session is not None
    assert session.user_id == USER_ID
    assert session.email == "a@acme.com"


def test_rejects_an_unsigned_cookie() -> None:
    settings = _settings()
    payload = auth._encode_payload(  # noqa: SLF001 - exercising the raw payload shape deliberately
        {"user_id": str(USER_ID), "email": "attacker@x", "issued_at": 0, "expires_at": 0}
    )

    assert auth.verify_session(payload, settings=settings, now=lambda: NOW) is None
    assert auth.verify_session(f"{payload}.not-a-real-signature", settings=settings, now=lambda: NOW) is None


def test_rejects_a_tampered_payload_even_with_a_valid_looking_signature() -> None:
    settings = _settings()
    cookie = auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=settings, now=lambda: NOW)
    signature = cookie.split(".")[1]
    tampered_payload = auth._encode_payload(  # noqa: SLF001
        {"user_id": str(USER_ID), "email": "attacker@evil.com", "issued_at": 0, "expires_at": 0}
    )

    assert auth.verify_session(f"{tampered_payload}.{signature}", settings=settings, now=lambda: NOW) is None


def test_does_not_throw_on_a_signature_length_mismatch() -> None:
    settings = _settings()
    cookie = auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=settings, now=lambda: NOW)
    payload = cookie.split(".")[0]

    assert auth.verify_session(f"{payload}.short", settings=settings, now=lambda: NOW) is None


def test_refuses_to_issue_when_secret_is_missing() -> None:
    settings = _settings(secret=None)

    try:
        auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=settings, now=lambda: NOW)
        assert False, "expected issue_session to refuse"
    except auth.SessionSecretMissingError:
        pass


def test_refuses_to_issue_when_secret_is_under_32_chars() -> None:
    settings = _settings(secret="short")

    try:
        auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=settings, now=lambda: NOW)
        assert False, "expected issue_session to refuse"
    except auth.SessionSecretMissingError:
        pass


def test_refuses_to_verify_when_secret_is_missing() -> None:
    issuing_settings = _settings()
    cookie = auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=issuing_settings, now=lambda: NOW)

    verifying_settings = _settings(secret=None)
    assert auth.verify_session(cookie, settings=verifying_settings, now=lambda: NOW) is None


def test_refuses_to_verify_when_secret_is_under_32_chars() -> None:
    issuing_settings = _settings()
    cookie = auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=issuing_settings, now=lambda: NOW)

    verifying_settings = _settings(secret="short")
    assert auth.verify_session(cookie, settings=verifying_settings, now=lambda: NOW) is None


def test_expired_session_fails_verification() -> None:
    settings = _settings()
    cookie = auth.issue_session(user_id=USER_ID, email="a@acme.com", settings=settings, now=lambda: NOW)

    later = NOW + timedelta(days=365)
    assert auth.verify_session(cookie, settings=settings, now=lambda: later) is None
