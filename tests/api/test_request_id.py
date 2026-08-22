"""§8: a request id on every request. Offline: no network, no database."""
from __future__ import annotations

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api.request_context import (
    REQUEST_ID_HEADER,
    RequestIdMiddleware,
    get_request_id,
)


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)

    @app.get("/echo")
    async def echo():  # type: ignore[no-untyped-def]
        return {"seen_in_context": get_request_id()}

    return app


def test_generates_a_request_id_when_none_supplied() -> None:
    client = TestClient(_app())

    response = client.get("/echo")

    header_value = response.headers[REQUEST_ID_HEADER]
    uuid.UUID(header_value)  # raises if not a valid uuid
    assert response.json()["seen_in_context"] == header_value


def test_reuses_a_caller_supplied_request_id() -> None:
    client = TestClient(_app())

    response = client.get("/echo", headers={REQUEST_ID_HEADER: "caller-supplied-id"})

    assert response.headers[REQUEST_ID_HEADER] == "caller-supplied-id"
    assert response.json()["seen_in_context"] == "caller-supplied-id"


def test_two_requests_without_a_header_get_different_ids() -> None:
    client = TestClient(_app())

    first = client.get("/echo").headers[REQUEST_ID_HEADER]
    second = client.get("/echo").headers[REQUEST_ID_HEADER]

    assert first != second
