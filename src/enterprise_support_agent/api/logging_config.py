"""Process-wide logging configuration (P2-037 follow-up, TASK-0008).

`RequestIdLogFilter` (`api/request_context.py`) has existed since the
request-id middleware landed, but nothing ever installed it on a
handler — `InlineIngestionRunner.run()`'s `logger.exception(...,
extra={"request_id": ...})` correctly attached `request_id` to the
`LogRecord`, but with no filter/formatter naming that field anywhere in
the logging config, it never reached the rendered log line an operator
greps by support code.

`configure_logging()` installs ONE handler on the root logger — a
`StreamHandler` (stdout, matching uvicorn's own default target so this
composes with `docker compose logs`) carrying `RequestIdLogFilter` and a
formatter whose format string names `%(request_id)s`. Every
`enterprise_support_agent.*` logger propagates to root by default (none
of this codebase's loggers set `propagate = False`), so this one
handler covers `api.errors`'s `logger.exception` and
`adapters.knowledge.ingestion_runner`'s alike — no per-logger wiring
needed. `RequestIdLogFilter.filter` already defaults to `"-"` when no
request context is active (e.g. a background/startup log line), so the
format string can require the field unconditionally.

`disable_existing_loggers: False` — this must NOT tear down uvicorn's
own `uvicorn`/`uvicorn.access`/`uvicorn.error` loggers (which uvicorn
configures with `propagate=False` and their own handlers); this config
only ever touches `root`, so uvicorn's request-access logging is
unaffected.

Called exactly once, from `api/main.py` at module import time (not from
`create_app()`, which the test suite calls per-test — reconfiguring the
root logger's handler list on every `create_app()` call would strip
pytest's `caplog` handler mid-test). Both the real process (`uvicorn
enterprise_support_agent.api.main:app`, `docker/app.Dockerfile`'s CMD)
and every test that imports `api.main` go through the same import, so
there is no separate `--log-config` flag to remember to pass."""
from __future__ import annotations

import logging.config

from enterprise_support_agent.api.request_context import RequestIdLogFilter

LOG_FORMAT = "%(asctime)s %(levelname)-8s request_id=%(request_id)s %(name)s: %(message)s"


def configure_logging(level: int = logging.INFO) -> None:
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {
                "request_id": {"()": RequestIdLogFilter},
            },
            "formatters": {
                "request_id": {"format": LOG_FORMAT},
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "request_id",
                    "filters": ["request_id"],
                    "stream": "ext://sys.stdout",
                },
            },
            "root": {
                "handlers": ["console"],
                "level": level,
            },
        }
    )
