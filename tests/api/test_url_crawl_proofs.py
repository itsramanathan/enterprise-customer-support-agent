"""TASK-0015 endgame — nine claims re-proposed on a CLEAN proof file.

WHY THIS FILE EXISTS. `tests/api/test_url_crawl.py` is a mutation surface within
this task: it was touched by six of the task's own commits.
`tools.harness._assertions.classify_amendment` compares the file's first
and last in-task contents and classifies the pair as `weakened`, because
`test_page_failures_progress_never_contains_a_raw_exception_or_an_ip`
replaced `all(entry["error_kind"] in CRAWL_FAILURE_KINDS ...)` with an
explicit `{"page_fetch_failed", "page_parse_failed", "page_too_large"}` at
bd6b596. That set is a strict SUBSET of `CRAWL_FAILURE_KINDS` — the
assertion got tighter, not looser: the three snapshot-level kinds
(`seed_fetch_failed`, `all_pages_failed`, `crawl_deadline_exceeded`)
describe the run, not a page, and admitting them into a per-page failure
list is exactly the confusion the narrowing forbids. The classifier sees a
symbolic constant replaced by a literal and cannot evaluate the subset
relation.

The rewrite was in fact a STRENGTHENING, and an independent reviewer
(`opus audit-0015`) read both sites and agreed. But `risk.py verify`
refuses a `weakened` classification UNCONDITIONALLY, declared or not, and
it is right to: a declaration cannot make a weakening admissible, it can
only make one visible. A `proof_amended` declaration here would be
laundering, not evidence.

The remedy `risk.py`'s own error message prescribes, and the one TASK-0011
group (g), TASK-0012's `test_parser_policy.py` and TASK-0013's
`test_knowledge_source_preview_proofs.py` set the precedent for:
re-propose the claims on a NEW file whose in-task history carries no
removal event. The tests below are VERBATIM copies of the originals — not
rewrites, not weakenings. The originals stay exactly where they are and
keep running; nothing is deleted, and the parked rows stay in the risk
record unlaundered as the reason this file was needed.

Only the ASSERTIONS are re-proposed here. The doubles, fixtures and
helpers are imported from the original module rather than copied: they are
shared infrastructure, not evidence, and a second divergent copy of a
500-line fake repository would rot into a different oracle than the one
the originals run against. What the mutation check reads is this file's
own git history, and what a reader needs to trust is the assertions —
both live here.

THIS FILE LANDS IN EXACTLY ONE COMMIT, which is what keeps it clean:
`risk.py` only classifies an amendment when a proof is touched by more
than one of the task's commits. A RED-then-GREEN pair on this file would
itself be a removal event and would reproduce the very defect it escapes.

RED IS PROVEN AT THE PARENT, NOT ON THE BRANCH. The production code these
claims describe already landed on this branch, so these tests cannot fail
at any commit the branch can still add — a RED commit here would be
theatre. The file is instead copied into a scratchpad worktree at 9a2c2bc
(`test(TASK-0015.3): RED — crawl orchestration, differential reuse and
partial-failure policy`) and run there.

What that RED actually is, stated precisely rather than rounded up: at
9a2c2bc the module under test does not exist, so the run ends in
`ModuleNotFoundError: No module named
'enterprise_support_agent.knowledge.url_crawl'` at collection — 1 error, 0
tests executed. That is weaker evidence than N failing assertions, and it
is worth naming as such. It is however EXACTLY the RED the originals had:
`tests/api/test_url_crawl.py` was run at that same commit and produced the
byte-identical collection error. There is no commit on this branch at
which `url_crawl` exists but these behaviours are absent — .3 landed the
module and its behaviour in one step — so no stronger parent is available
to either file, and manufacturing one by deleting code would be inventing
evidence rather than recording it.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from enterprise_support_agent.knowledge.url_crawl import (
    CRAWL_FAILURE_KINDS,
    CrawlAllPagesFailedError,
    CrawlDeadlineExceededError,
    CrawlSeedFetchFailedError,
    PageStatus,
)
from enterprise_support_agent.ports.url_fetch import FetchRefused, FetchResponse

from .test_url_crawl import (
    CrawlRepositoryDouble,
    FakeClock,
    FakeFetcher,
    RecordingSleep,
    START,
    crawl,
    crawl_settings,
    html_page,
    ok_response,
    one_source_fixture,
    sync_job,
    url_source,
)


def test_activation_uses_the_existing_compare_and_swap() -> None:
    """§15.3: "Activation flips the source's `active_version_id` to the new
    snapshot through the EXISTING compare-and-swap; no second activation
    path is introduced." `expected_previous` must be the version that was
    active when the run STARTED, and the tombstone sweep runs only after a
    successful CAS."""
    seed = "https://example.com/"
    previously_active = uuid.uuid4()

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {seed: ok_response(seed, html_page("index"))},
            seed_urls=[seed],
            active_version_id=previously_active,
        )
        result = await crawl(repository, job, fetcher)

        assert len(repository.activations) == 1
        activation = repository.activations[0]
        assert activation["expected_previous"] == previously_active
        assert activation["version_id"] == result.source_version_id
        assert activation["job_id"] == job.job.id
        assert activation["lease_owner"] == "worker:test:1"
        assert repository.tombstone_calls == [(repository.source.id, result.source_version_id)]
        assert repository.calls.index("activate_version") < repository.calls.index("tombstone_pages_absent_from")

    asyncio.run(_run())

def test_wall_clock_cap_ends_the_crawl_and_fails_the_job() -> None:
    """§15.8 failure condition 3: "the job exceeds its wall-clock cap,
    `KNOWLEDGE_CRAWL_WALL_CLOCK_S`". The clock is advanced by the fetcher
    itself, so the deadline is reached deterministically without any test
    waiting on real time."""
    seed = "https://example.com/"
    a = "https://example.com/a"

    async def _run() -> None:
        clock = FakeClock()
        repository, job, fetcher = one_source_fixture({}, seed_urls=[seed, a])

        async def _slow(url: str) -> None:
            clock.advance(20)

        fetcher = FakeFetcher(
            {seed: ok_response(seed, html_page("index")), a: ok_response(a, html_page("a"))},
            gate=_slow,
        )
        with pytest.raises(CrawlDeadlineExceededError):
            await crawl(
                repository,
                job,
                fetcher,
                settings=crawl_settings(knowledge_crawl_wall_clock_s=10, knowledge_crawl_concurrency=1),
                clock=clock,
            )

        assert repository.activations == []
        assert repository.sync_outcomes[-1]["ok"] is False

    asyncio.run(_run())

def test_per_host_concurrency_is_never_exceeded() -> None:
    """`KNOWLEDGE_CRAWL_PER_HOST` (default 1) bounds in-flight fetches per
    host; `KNOWLEDGE_CRAWL_CONCURRENCY` bounds them globally. Asserted
    from the fetcher's own observed concurrent entries — an assertion on a
    semaphore's `_value` would be testing the crawl's construction rather
    than its behaviour (brief)."""
    host_a = [f"https://a.example.com/{n}" for n in range(6)]
    host_b = [f"https://b.example.com/{n}" for n in range(6)]

    async def _run() -> None:
        workspace_id, agent_id, user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        source = url_source(
            workspace_id=workspace_id,
            agent_id=agent_id,
            seed_urls=host_a + host_b,
            allowed_domains=["a.example.com", "b.example.com"],
        )
        repository = CrawlRepositoryDouble(workspace_id=workspace_id, agent_id=agent_id, source=source)
        job = sync_job(source, requested_by=user_id)

        async def _yield_a_few(url: str) -> None:
            for _ in range(4):
                await asyncio.sleep(0)

        fetcher = FakeFetcher(
            {url: ok_response(url, html_page(f"page {url}")) for url in host_a + host_b},
            gate=_yield_a_few,
        )
        await crawl(
            repository,
            job,
            fetcher,
            settings=crawl_settings(knowledge_crawl_concurrency=4, knowledge_crawl_per_host=2),
        )

        assert fetcher.max_live_per_host["a.example.com"] <= 2, fetcher.max_live_per_host
        assert fetcher.max_live_per_host["b.example.com"] <= 2, fetcher.max_live_per_host
        assert fetcher.max_live_total <= 4, fetcher.max_live_total
        assert fetcher.max_live_total > 1, "the crawl ran fully serially — the concurrency bound is untested"

    asyncio.run(_run())

def test_a_single_page_failure_does_not_fail_the_snapshot() -> None:
    """§15.8: "A per-page failure does not fail the snapshot." Two of
    three pages fetch cleanly; the third refuses. The crawl still
    activates, and the failure is reported in `progress.page_failures`
    rather than raised."""
    seed = "https://example.com/"
    good = "https://example.com/a"
    bad = "https://example.com/b"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {
                seed: ok_response(seed, html_page("index page")),
                good: ok_response(good, html_page("good page")),
                bad: FetchRefused("transport", "unreachable"),
            },
            seed_urls=[seed, good, bad],
        )
        result = await crawl(repository, job, fetcher)

        assert len(result.failures) == 1
        assert result.failures[0].canonical_url == bad
        assert result.failures[0].status == PageStatus.FAILED
        assert result.failures[0].error_kind in CRAWL_FAILURE_KINDS
        assert result.fetched == 2
        assert len(repository.activations) == 1
        assert repository.sync_outcomes[-1]["ok"] is True

        progress = repository.progress_writes[-1]["progress"]
        assert isinstance(progress, dict)
        assert [entry["canonical_url"] for entry in progress["page_failures"]] == [bad]

    asyncio.run(_run())

def test_a_failed_page_keeps_its_previous_version_in_the_new_snapshot() -> None:
    """§15.8: "A page whose fetch fails keeps its previous page version in
    the new snapshot, if it has one, by the same membership-row mechanism
    §15.3 uses for reuse." The failing page has an active page version, so
    the new snapshot must carry a membership row pointing at it — the page
    keeps serving its last good content."""
    seed = "https://example.com/"
    flaky = "https://example.com/flaky"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {
                seed: ok_response(seed, html_page("index")),
                flaky: FetchRefused("transport", "unreachable"),
            },
            seed_urls=[seed, flaky],
            active_version_id=uuid.uuid4(),
        )
        previous_page = await repository.upsert_page(
            repository.workspace_id, repository.agent_id, repository.source.id, canonical_url=flaky, now=START
        )
        previous_version = await repository.insert_page_version(
            previous_page.id,
            fetched_at=START,
            http_status=200,
            content_sha256="old-sha",
            content="last good content",
            byte_size=17,
        )
        repository.active_page_versions[flaky] = previous_version.id

        result = await crawl(repository, job, fetcher)

        snapshot_members = {pv for sv, pv, _ in repository.members if sv == result.source_version_id}
        assert previous_version.id in snapshot_members, (
            "a failed page with an active version must be carried forward into the new snapshot"
        )
        assert any(outcome.canonical_url == flaky and outcome.status == PageStatus.FAILED for outcome in result.pages)

    asyncio.run(_run())

def test_seed_fetch_failure_fails_the_snapshot() -> None:
    """§15.8 failure condition 1: "the seed fetch fails (there is nothing
    to crawl)". Every seed refuses, so the whole snapshot fails — and
    `record_sync_outcome` is still written, with `ok=False` and a
    TRANSLATED code (never `str(exc)`)."""
    seed = "https://example.com/"

    async def _run() -> None:
        repository, job, fetcher = one_source_fixture(
            {seed: FetchRefused("address_forbidden", "refused", reason="loopback")},
            seed_urls=[seed],
        )
        with pytest.raises(CrawlSeedFetchFailedError):
            await crawl(repository, job, fetcher)

        assert repository.activations == []
        outcome = repository.sync_outcomes[-1]
        assert outcome["ok"] is False
        error = outcome["error"]
        assert isinstance(error, str) and "Support code:" in error
        assert "FetchRefused" not in error and "refused" not in error

    asyncio.run(_run())

def test_all_pages_failing_fails_the_snapshot() -> None:
    """§15.8 failure condition 2, and the reviewer's adversarial case 5:
    the predicate is "every ATTEMPTED page failed", not "`max_pages`
    failures occurred". This site has three pages and `max_pages` is 200;
    3/3 failing must fail the snapshot.

    The frontier here reaches PAST its seeds — a sitemap the crawl reads
    successfully contributes two more pages — which is what separates
    this from `seed_fetch_failed`. §15.8 glosses condition 1 as "the seed
    fetch fails (THERE IS NOTHING TO CRAWL)"; here there was plenty to
    crawl and every bit of it failed. Without a non-seed frontier the two
    conditions are indistinguishable and one of them is dead code."""
    seed = "https://example.com/"
    sitemap = "https://example.com/sitemap.xml"
    a = "https://example.com/a"
    b = "https://example.com/b"
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{a}</loc></url><url><loc>{b}</loc></url>"
        "</urlset>"
    ).encode("utf-8")

    async def _run() -> None:
        repository, job, _ = one_source_fixture(
            {}, seed_urls=[seed], sitemap_urls=[sitemap], max_pages=200
        )
        fetcher = FakeFetcher(
            {
                sitemap: FetchResponse(
                    final_url=sitemap,
                    status=200,
                    headers={"content-type": "application/xml"},
                    body=sitemap_xml,
                    truncated=False,
                ),
                seed: FetchRefused("transport", "unreachable"),
                a: FetchRefused("transport", "unreachable"),
                b: FetchRefused("timeout", "slow"),
            }
        )
        with pytest.raises(CrawlAllPagesFailedError):
            await crawl(repository, job, fetcher, settings=crawl_settings(knowledge_crawl_max_pages=200))

        assert {a, b} <= set(fetcher.requested), "the sitemap pages must actually have been attempted"
        assert repository.activations == []
        assert repository.sync_outcomes[-1]["ok"] is False

    asyncio.run(_run())

def test_a_page_is_retried_three_times_with_growing_backoff() -> None:
    """§15.8: "Each page gets up to `KNOWLEDGE_CRAWL_PAGE_ATTEMPTS`
    attempts with exponential backoff between attempts."

    The assertion is on the REQUESTED delays and on the attempt count, not
    on elapsed time — `RecordingSleep` returns immediately. A `transport`
    refusal is retried (it is the transport outcome, not a policy
    decision); the delays must strictly grow.
    """
    seed = "https://example.com/"

    async def _run() -> None:
        attempts: list[int] = []

        def _always_transport() -> BaseException:
            attempts.append(1)
            return FetchRefused("transport", "unreachable")

        repository, job, _ = one_source_fixture({}, seed_urls=[seed])
        fetcher = FakeFetcher({seed: _always_transport})
        sleep = RecordingSleep()

        with pytest.raises(CrawlSeedFetchFailedError):
            await crawl(
                repository,
                job,
                fetcher,
                settings=crawl_settings(knowledge_crawl_page_attempts=3),
                sleep=sleep,
            )

        assert len(attempts) == 3, f"expected 3 attempts, saw {len(attempts)}"
        assert len(sleep.delays) == 2, f"expected 2 backoffs between 3 attempts, saw {sleep.delays}"
        assert sleep.delays[1] > sleep.delays[0], f"backoff must grow, got {sleep.delays}"

    asyncio.run(_run())

def test_page_failures_progress_never_contains_a_raw_exception_or_an_ip() -> None:
    """§15.8: `progress.page_failures`' `error_kind` "is never a raw
    exception string and never a resolved IP address — a failure record
    that leaked the address a hostname resolved to would hand back exactly
    the network information §14.2 exists to withhold."

    The underlying failure deliberately carries both a private address and
    a credential in its message; neither may appear anywhere in the
    serialised progress."""
    seed = "https://example.com/"
    leaky = "https://example.com/leaky"

    async def _run() -> None:
        repository, job, _ = one_source_fixture({}, seed_urls=[seed, leaky])
        fetcher = FakeFetcher(
            {
                seed: ok_response(seed, html_page("index")),
                leaky: FetchRefused(
                    "address_forbidden",
                    "refused: example.com resolved to 10.0.0.5 while presenting secret-token",
                    reason="private_v4",
                ),
            }
        )
        await crawl(repository, job, fetcher)

        serialised = json.dumps(repository.progress_writes[-1]["progress"], default=str)
        assert "10.0.0.5" not in serialised, serialised
        assert "secret-token" not in serialised, serialised
        assert "FetchRefused" not in serialised, serialised
        failures = repository.progress_writes[-1]["progress"]["page_failures"]  # type: ignore[index]
        # PER-PAGE kinds only. `seed_fetch_failed`, `all_pages_failed` and
        # `crawl_deadline_exceeded` describe the snapshot, not a page, and
        # are reported on the job row's own `error` — listing them here
        # would tell a builder that N pages failed when the run actually
        # ran out of time once.
        assert failures and all(
            entry["error_kind"] in {"page_fetch_failed", "page_parse_failed", "page_too_large"}
            for entry in failures
        )
        assert all(set(entry) == {"canonical_url", "error_kind", "http_status"} for entry in failures)

    asyncio.run(_run())
