"""`python -m enterprise_support_agent.knowledge.sync_scheduler` — the
compose `scheduler` service (TASK-0010 group (c), `docs/specs/
phase2-contracts.md` §11.4, ADR 0038). Sleeps until the next
`KNOWLEDGE_SYNC_DUE_AT` (UTC) and calls `sync_due.enqueue_due` — the SAME
enqueue function `python -m enterprise_support_agent.knowledge.sync_due`
uses, imported rather than duplicated, so there is exactly one enqueue
call site regardless of which process runs it. Imports NO stage code,
same discipline as `sync_due.py` — this module never imports
`ingestion_pipeline`, `ingestion_runner`, or any `embedding_*`/
`chunking_*` module. A K8s CronJob replaces this loop in Phase 7.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta, timezone

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.knowledge.sync_due import enqueue_due

__all__ = ["main", "run_forever", "seconds_until_next"]

logger = logging.getLogger("enterprise_support_agent.knowledge.sync_scheduler")


def seconds_until_next(now: datetime, hhmm: str) -> float:
    """Seconds from `now` (tz-aware) until the next occurrence of `hhmm`
    ("HH:MM", UTC): later today if `hhmm` hasn't happened yet today,
    otherwise tomorrow. `now` exactly equal to today's `hhmm` counts as
    "already passed" (-> tomorrow) — the loop only ever sleeps a positive
    number of seconds, so this can never cause a double-fire; it only
    decides which of two equally-valid targets an exact-second coincidence
    resolves to."""
    hour, minute = (int(p) for p in hhmm.split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return (candidate - now).total_seconds()


async def run_forever(settings: Settings, *, stop: asyncio.Event) -> None:
    """Loops until `stop` is set: sleeps until the next due-at, enqueues
    once, and repeats. A SIGTERM/SIGINT during the sleep (`stop.wait()`
    resolves early) exits immediately without enqueuing — the same
    "current work finishes, nothing new starts" shape `ingestion_worker.
    run_forever` uses, applied here to "no partial/duplicate enqueue on
    shutdown" instead of "no partial claim on shutdown"."""
    while not stop.is_set():
        delay = seconds_until_next(datetime.now(timezone.utc), settings.knowledge_sync_due_at)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
            return  # stop was set during the sleep — exit without enqueuing
        except asyncio.TimeoutError:
            pass
        if stop.is_set():
            return
        now = datetime.now(timezone.utc)
        count = await enqueue_due(settings, now=now)
        logger.info("scheduler enqueued %s source_sync job(s) at %s", count, now.isoformat())


async def _amain(settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    next_delay = seconds_until_next(datetime.now(timezone.utc), settings.knowledge_sync_due_at)
    logger.info(
        "sync scheduler starting due_at=%s next_fire_in=%.0fs", settings.knowledge_sync_due_at, next_delay
    )
    await run_forever(settings, stop=stop)
    logger.info("sync scheduler stopped")


def main() -> None:
    configure_logging()
    settings = Settings()
    asyncio.run(_amain(settings))


if __name__ == "__main__":
    main()
