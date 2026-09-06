"""P2-037 follow-up (TASK-0008): `RequestIdLogFilter` (`api/request_context.py`)
was defined but never installed on any logger/handler anywhere in the
app — `InlineIngestionRunner`'s `logger.exception(..., extra={"request_id":
...})` correctly attached `request_id` to the `LogRecord` (proven by
`tests/adapters/test_ingestion_runner.py::test_ingestion_failure_is_logged_with_the_request_id`
via `caplog`), but nothing ever rendered it into the actual log line an
operator greps — `docker compose logs app | grep <support code>` found
nothing. This file proves the app's real logging configuration (built the
same way the process builds it — `api.logging_config.configure_logging`,
called once from `api/main.py` at import time, the same path both
`uvicorn enterprise_support_agent.api.main:app` and every test importing
`api.main` go through) actually renders `request_id` into formatted
output, not just onto the `LogRecord` object.
"""
from __future__ import annotations

import io
import logging

from enterprise_support_agent.api import main  # noqa: F401 - import triggers configure_logging() once
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.api.request_context import RequestIdLogFilter, _request_id_var


def _configured_handler() -> logging.Handler:
    configure_logging()
    root = logging.getLogger()
    matching = [h for h in root.handlers if any(isinstance(f, RequestIdLogFilter) for f in h.filters)]
    assert matching, "expected a root logger handler carrying a RequestIdLogFilter"
    return matching[0]


def test_request_id_log_filter_is_installed_on_the_root_logger() -> None:
    handler = _configured_handler()
    assert handler.formatter is not None
    fmt = getattr(handler.formatter, "_fmt", None) or handler.formatter._style._fmt  # type: ignore[union-attr]
    assert "%(request_id)s" in fmt, "the configured formatter must render request_id"


def test_configured_handler_renders_the_request_id_for_a_record_carrying_one() -> None:
    handler = _configured_handler()
    stream = io.StringIO()
    original_stream = handler.stream  # type: ignore[attr-defined]
    handler.setStream(stream)  # type: ignore[attr-defined]
    logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")
    try:
        token = _request_id_var.set("corr-8f2a1e3c")
        try:
            logger.error("something failed", extra={"request_id": "corr-8f2a1e3c"})
        finally:
            _request_id_var.reset(token)
    finally:
        handler.setStream(original_stream)  # type: ignore[attr-defined]
    output = stream.getvalue()
    assert "corr-8f2a1e3c" in output, f"expected the request id to appear in the rendered log line: {output!r}"


def test_filter_does_not_clobber_an_explicit_request_id_passed_via_extra() -> None:
    """Regression: `RequestIdLogFilter.filter` used to unconditionally set
    `record.request_id = _request_id_var.get() or "-"`, which overwrote
    an explicit `logger.exception(..., extra={"request_id": ...})` value
    with "-" whenever there was no live request context — exactly
    `InlineIngestionRunner`'s situation in every offline unit test (and
    any future inline/background caller with its own request id but no
    ambient contextvar). The filter must only fill in a default for
    records that didn't already carry one."""
    handler = _configured_handler()
    stream = io.StringIO()
    original_stream = handler.stream  # type: ignore[attr-defined]
    handler.setStream(stream)  # type: ignore[attr-defined]
    logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")
    token = _request_id_var.set(None)  # no ambient request context
    try:
        logger.error("failed outside any request", extra={"request_id": "explicit-req-42"})
    finally:
        _request_id_var.reset(token)
        handler.setStream(original_stream)  # type: ignore[attr-defined]
    output = stream.getvalue()
    assert "explicit-req-42" in output, f"explicit extra request_id must survive: {output!r}"
    assert "request_id=-" not in output


def test_configured_handler_renders_a_default_marker_when_no_request_id_is_present() -> None:
    """A record from a logger reached with no request context at all
    (`RequestIdLogFilter.filter` falls back to `"-"`) must still render —
    the format string can't require the field to be present, or every
    third-party/background record would break formatting."""
    handler = _configured_handler()
    stream = io.StringIO()
    original_stream = handler.stream  # type: ignore[attr-defined]
    handler.setStream(stream)  # type: ignore[attr-defined]
    logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")
    token = _request_id_var.set(None)
    try:
        logger.warning("no request context here")
    finally:
        _request_id_var.reset(token)
        handler.setStream(original_stream)  # type: ignore[attr-defined]
    output = stream.getvalue()
    assert "request_id=-" in output, f"expected the default '-' marker in the rendered log line: {output!r}"
