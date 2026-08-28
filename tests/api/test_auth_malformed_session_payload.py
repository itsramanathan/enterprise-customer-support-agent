"""TASK-0004 prerequisite (plan §4, spec §6): `verify_session` must be
fail-closed on a malformed `user_id` inside an otherwise validly-signed
cookie — 401 `unauthenticated`, never a 500. Every new knowledge route
sits behind `require_session`/`require_membership`, so this landmine has
to be closed before those routes exist.

Both shapes below carry a REAL signature over the payload bytes actually
sent — `auth._sign` / `auth._encode_payload` are used directly (see
`tests/api/test_auth_session.py`'s established pattern for exercising the
raw payload shape) rather than going through `issue_session`, which only
ever accepts a real `uuid.UUID` and cannot construct either attack shape.

Exercised against a real route (`GET /api/v1/workspaces`) rather than
`verify_session` in isolation, per the house rule that a fail-closed
auth claim must be proven at the boundary a caller actually hits, not
just at the function that happens to implement it — `require_session`
call sites elsewhere (`require_membership`) could in principle swallow or
re-wrap an exception `verify_session` raises, which a unit test on
`verify_session` alone would not catch. The route needs no repository
double: `require_session` is called (and raises) inside the handler
body, before `list_memberships_for_user` is ever awaited, so a request
that never authenticates never calls a repository method — but FastAPI
still resolves the `repository: ... = Depends(get_repository)`
DECLARATION before entering the handler body regardless of what the
handler does with it, and `get_repository_for_tenancy` (TASK-0004) reads
`request.app.state.pool`. That means the app's lifespan must actually
run for this test to construct the repository at all (the pool itself is
never acquired-from, just referenced) — `with TestClient(...) as client:`,
not a bare `TestClient(...)`, which Starlette never sends startup/shutdown
events through. `min_size=0` on the pool (`api/main.py`) keeps this
offline: pool CREATION touches no network, only a real `acquire()` would.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app

SETTINGS = Settings(session_secret="a" * 32)


@contextmanager
def _client() -> Iterator[TestClient]:
    with TestClient(create_app(SETTINGS)) as client:
        yield client


def _signed_cookie(payload_bytes: bytes) -> str:
    assert SETTINGS.session_secret is not None
    payload = auth._b64url_encode(payload_bytes)  # noqa: SLF001 - constructing an attack payload deliberately
    signature = auth._sign(payload, SETTINGS.session_secret)  # noqa: SLF001
    return f"{payload}.{signature}"


def test_validly_signed_cookie_with_non_uuid_user_id_is_401_not_500() -> None:
    # All four required fields are present with the right JSON types
    # (`_is_session_payload` only checks `isinstance(..., str)` /
    # `isinstance(..., int)`, never that `user_id` parses as a UUID), so
    # this cookie passes every guard in `verify_session` up to
    # `uuid.UUID(parsed["user_id"])` — which is OUTSIDE the
    # `except (ValueError, UnicodeDecodeError)` block that only wraps the
    # `json.loads` call a few lines above it. `uuid.UUID` on a
    # non-UUID string raises `ValueError` uncaught, which FastAPI's
    # catch-all handler turns into a 500 `internal_error` today.
    import json

    payload_bytes = json.dumps(
        {
            "user_id": "not-a-uuid-at-all",
            "email": "attacker@example.com",
            "issued_at": 0,
            "expires_at": 4102444800,  # year 2100 - never expires for this test
        },
        separators=(",", ":"),
    ).encode("utf-8")
    cookie = _signed_cookie(payload_bytes)

    with _client() as client:
        response = client.get("/api/v1/workspaces", cookies={auth.SESSION_COOKIE: cookie})

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "unauthenticated"


def test_validly_signed_cookie_over_non_json_payload_is_401_pin() -> None:
    # Pin, not a fix target: `binascii.Error`/`json.JSONDecodeError` both
    # subclass `ValueError`, so the existing `except (ValueError,
    # UnicodeDecodeError)` around `json.loads(...)` already catches this
    # shape and `verify_session` already returns `None` -> 401. Kept as a
    # permanent regression test so a future refactor of that except clause
    # can't silently narrow it back open.
    cookie = _signed_cookie(b"this is not json at all")

    with _client() as client:
        response = client.get("/api/v1/workspaces", cookies={auth.SESSION_COOKIE: cookie})

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "unauthenticated"
