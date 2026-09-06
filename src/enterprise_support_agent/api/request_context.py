"""Request-id generation and propagation (§5 error contract: every error
envelope carries `request_id`; §8 requires it on every request and log
line). One id per request, reused if the caller already supplied one, and
readable from anywhere via a contextvar so log records can attach it
without threading it through every function signature.
"""
from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"

_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def get_request_id() -> str:
    """Returns the current request's id, or a fresh one if called outside a
    request (e.g. from the seed script)."""
    return _request_id_var.get() or str(uuid.uuid4())


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER)
        request_id = incoming if incoming else str(uuid.uuid4())
        token = _request_id_var.set(request_id)
        try:
            request.state.request_id = request_id
            response = await call_next(request)
        finally:
            _request_id_var.reset(token)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response


class RequestIdLogFilter(logging.Filter):
    """Attaches the current request id to every log record so it shows up
    in the log line, per §8 ("request ID ... on every log line"). Only
    fills in a DEFAULT — never overwrites a `request_id` a caller already
    set explicitly via `logger.exception(..., extra={"request_id": ...})`
    (e.g. `InlineIngestionRunner`'s single catch, `adapters/knowledge/
    ingestion_runner.py`): that caller's own id is the correct one to log
    even when there is no live request contextvar (any offline/background
    caller), and an unconditional overwrite here used to silently replace
    it with "-" (P2-037 follow-up, TASK-0008 —
    `tests/api/test_logging_correlation.py::test_filter_does_not_clobber_an_explicit_request_id_passed_via_extra`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = _request_id_var.get() or "-"
        return True
