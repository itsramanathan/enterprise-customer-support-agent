"""§5 error envelope: `{ code, message, request_id, details? }`, no other
shape. Offline: no network, no database."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api.errors import AppError, install_error_handlers
from enterprise_support_agent.api.request_context import REQUEST_ID_HEADER, RequestIdMiddleware


def _app_with_route(*, raises: Exception) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    @app.get("/boom")
    async def boom():  # type: ignore[no-untyped-def]
        raise raises

    return app


def test_app_error_envelope_has_exactly_the_stable_fields() -> None:
    app = _app_with_route(raises=AppError("could not do the thing", details={"field": "x"}))
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/boom")

    body = response.json()
    assert response.status_code == 400
    assert set(body.keys()) == {"code", "message", "request_id", "details"}
    assert body["code"] == "bad_request"
    assert body["message"] == "could not do the thing"
    assert body["details"] == {"field": "x"}


def test_app_error_without_details_omits_the_key() -> None:
    app = _app_with_route(raises=AppError("no details here"))
    client = TestClient(app, raise_server_exceptions=False)

    body = client.get("/boom").json()

    assert set(body.keys()) == {"code", "message", "request_id"}


def test_unexpected_exception_never_leaks_internal_detail() -> None:
    app = _app_with_route(raises=RuntimeError("db password is hunter2"))
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/boom")
    body = response.json()

    assert response.status_code == 500
    assert body["code"] == "internal_error"
    assert "hunter2" not in body["message"]
    assert set(body.keys()) == {"code", "message", "request_id"}


def test_error_envelope_request_id_matches_response_header() -> None:
    app = _app_with_route(raises=AppError("x"))
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/boom", headers={REQUEST_ID_HEADER: "req-123"})

    assert response.headers[REQUEST_ID_HEADER] == "req-123"
    assert response.json()["request_id"] == "req-123"
