"""The one stable error envelope (§5): `{ code, message, request_id, details? }`.
User-facing `message` must stay safe and actionable; anything diagnostic
goes to the logger, never into the response body.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from enterprise_support_agent.api.request_context import get_request_id

logger = logging.getLogger("enterprise_support_agent.api")


class AppError(Exception):
    """Base for errors an inbound handler is allowed to surface to a
    caller. Raise a subclass with a stable `code` and a safe `message`;
    put anything sensitive in `details` only when `details` is meant for
    the caller (e.g. a readiness failure), never a stack trace."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "bad_request"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class UnauthenticatedError(AppError):
    """No valid session at all (spec §6). Distinct from `ForbiddenError`:
    a valid session for the wrong workspace is always 404, never 401/403."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthenticated"


class ForbiddenError(AppError):
    """A real member whose role is below the route's requirement (spec §3
    gap: only non-membership is specified as 404; a known member already
    knows the workspace exists, so 403 leaks nothing new here)."""

    status_code = status.HTTP_403_FORBIDDEN
    code = "forbidden"


class ConflictError(AppError):
    """An illegal lifecycle transition (spec §4's state machine, "anything
    else -> 409") or another mutation that would violate the config
    versioning invariants — e.g. publishing with no draft to publish."""

    status_code = status.HTTP_409_CONFLICT
    code = "conflict"


class NotFoundError(AppError):
    """Shared by `routes/v1.py` and `api/tenancy.py`'s `require_membership`
    so non-membership and "this workspace/agent doesn't exist" always
    raise the exact same type — same status, same code, same message
    shape — never distinguishable to a caller (spec §3)."""

    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"


class LengthRequiredError(AppError):
    """TASK-0011 (`docs/specs/phase2-contracts.md` §12.3): a multipart
    upload with no `Content-Length` header — the reservation needs an
    upper bound before any byte is read, so this is refused before the
    body is touched at all."""

    status_code = status.HTTP_411_LENGTH_REQUIRED
    code = "length_required"


class UploadTooLargeError(AppError):
    """TASK-0011 (§12.3): `Content-Length` over
    `KNOWLEDGE_UPLOAD_MAX_BYTES` (refused before any body byte is read)
    or a file part that overruns its declared/max bytes mid-stream
    (refused there, with the temp object deleted and the reservation
    released)."""

    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    code = "upload_too_large"


class StorageQuotaExceededHttpError(AppError):
    """TASK-0011 (§12.3): `used_bytes + expected_bytes > quota_bytes`
    under `workspace_storage`'s row lock — distinct `code` from the
    generic `ConflictError` ("conflict") because §12.9's proofs pin the
    specific string `storage_quota_exceeded`, not just a 409 status."""

    status_code = status.HTTP_409_CONFLICT
    code = "storage_quota_exceeded"


class BlobNotAvailableHttpError(AppError):
    """TASK-0011 (§12.3/§12.5): a blob that is not in the state a caller
    needs (finalize's `reconcile || finalize` race; a download request
    for a non-`finalized` blob). Distinct `code` from `ConflictError` for
    the same reason `StorageQuotaExceededHttpError` is."""

    status_code = status.HTTP_409_CONFLICT
    code = "blob_not_available"


class MultipartInvalidHttpError(AppError):
    """TASK-0011 (§12.3): a missing/invalid multipart boundary, malformed
    framing, an oversized non-file field, or zero/multiple file parts —
    `api/multipart_stream.py::MultipartInvalidError`'s HTTP-layer
    translation."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "multipart_invalid"


def _envelope(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message, "request_id": get_request_id()}
    if details is not None:
        body["details"] = details
    return body


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    return JSONResponse(status_code=exc.status_code, content=_envelope(exc.code, exc.message, exc.details))


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    message = exc.detail if isinstance(exc.detail, str) else "Request could not be completed."
    return JSONResponse(status_code=exc.status_code, content=_envelope("http_error", message))


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # jsonable_encoder, not raw exc.errors(): a field_validator that raises
    # a bare ValueError (e.g. routes/v1.py's blank-name/model_id checks)
    # leaves that exception object sitting in ctx.error, and plain
    # json.dumps can't serialize it. FastAPI's own default handler runs
    # errors() through jsonable_encoder for exactly this reason; this
    # custom handler skipped it before anything in this codebase's
    # validators actually raised inside a field_validator.
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=_envelope(
            "validation_error",
            "The request could not be validated.",
            {"errors": jsonable_encoder(exc.errors())},
        ),
    )


async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled exception while processing %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=_envelope("internal_error", "Something went wrong. Please try again."),
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)
