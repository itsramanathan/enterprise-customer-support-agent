"""`python -m enterprise_support_agent.knowledge.sync_scheduler` — the
compose `scheduler` service (TASK-0010 group (c), `docs/specs/
phase2-contracts.md` §11.4, ADR 0038). Sleeps until the next
`KNOWLEDGE_SYNC_DUE_AT` (UTC) and calls `sync_due.enqueue_due` — the SAME
enqueue function `python -m enterprise_support_agent.knowledge.sync_due`
uses, imported rather than duplicated, so there is exactly one enqueue
call site regardless of which process runs it. Imports NO stage code,
same discipline as `sync_due.py` — this module never imports
`ingestion_pipeline`, `ingestion_runner`, `ingestion_worker`,
`blob_reconciler`, or any `embedding_*`/`chunking_*` module. A K8s
CronJob replaces this loop in Phase 7.

TASK-0015 (§15.9), backoff vs. this loop's tick — stated because it is a
real rounding, not an accident. `_sync_due_loop` fires ONCE A DAY, at
`KNOWLEDGE_SYNC_DUE_AT`. §15.9's first two backoff steps (+1 h, +4 h) are
both shorter than that interval, so in this deployment they do not
produce a retry an hour or four hours later: they produce one at the next
nightly tick. A source that fails three times gets `next_sync_at = now +
24 h`, and if that lands even a minute after the tick it waits until the
tick AFTER — two nights, not one.

That is accepted rather than worked around. `schedule_hours` is 24 or
168, so the sub-tick backoff steps were never going to be observable at
this cadence; what they exist for is ORDERING — a failing source is
always scheduled later than a healthy one, and never re-enqueued inside
the same sweep. Fixing the rounding would mean a scheduler tick shorter
than the shortest backoff, i.e. an hourly loop, which is a different
design (and the K8s CronJob that replaces this loop in Phase 7 is where
that decision belongs). Nothing here computes backoff: the arithmetic is
`repository.record_sync_outcome`'s alone (§15.9), and this loop only ever
reads its result through `next_sync_at`.

TASK-0011 (§12.4): the same process ALSO fires
`blob_reconcile.enqueue_blob_reconcile` every
`KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS` — one loop, two independent
timers, each computed fresh after its own fire so a slow enqueue never
skews the other's schedule. The nightly sync-due behaviour above is
unchanged; this is purely additive.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta, timezone

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.knowledge.blob_reconcile import enqueue_blob_reconcile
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


async def _sync_due_loop(settings: Settings, *, stop: asyncio.Event) -> None:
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


async def _blob_reconcile_loop(settings: Settings, *, stop: asyncio.Event) -> None:
    """TASK-0011 (§12.4): a second, independent timer on the same
    process — sleeps `KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS`, fires
    `enqueue_blob_reconcile` once, repeats. Same "stop during sleep exits
    without enqueuing" shape as `_sync_due_loop` above; the two loops
    never share state and a slow enqueue on one never skews the other's
    schedule, since each recomputes its own delay fresh after its own
    fire."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.knowledge_blob_reconcile_interval_seconds)
            return
        except asyncio.TimeoutError:
            pass
        if stop.is_set():
            return
        now = datetime.now(timezone.utc)
        # TASK-0011 (g) fix: the compose scheduler's own production enqueue genuinely
        # spans every workspace — workspace_id=None is the explicit opt-in to that
        # sweep, not an accidental omission.
        job_id = await enqueue_blob_reconcile(settings, now=now, workspace_id=None)
        logger.info(
            "scheduler enqueued blob_reconcile job=%s at %s",
            job_id if job_id is not None else "already-queued",
            now.isoformat(),
        )


async def run_forever(settings: Settings, *, stop: asyncio.Event) -> None:
    """Runs both scheduler timers concurrently until `stop` is set — the
    nightly `source_sync` due-set enqueue (unchanged) and the
    `blob_reconcile` interval enqueue (TASK-0011, §12.4), one loop
    process, two independent timers."""
    await asyncio.gather(
        _sync_due_loop(settings, stop=stop),
        _blob_reconcile_loop(settings, stop=stop),
    )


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
