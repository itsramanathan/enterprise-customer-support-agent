"""Closed error-translation table for ingestion failures (P2-037 /
TASK-0008; `.harness/tasks/TASK-0008.analysis.yaml`). Extends the pattern
`api/errors.py` already uses for HTTP errors (translated envelope kept
separate from the diagnostic, which goes only to the logger) to the
persisted `IngestionJob.error` field: `InlineIngestionRunner.run()`'s
single catch (`adapters/knowledge/ingestion_runner.py`) must never store
`str(exc)` — an internal message (an env var name, an exception class, a
DSN, a traceback) reaching a builder's screen is exactly the class of bug
this closes (docs/specs/phase2-contracts.md §1/§2: `IngestionJob.error`
is "user-visible; never a stack trace").

`classify` maps an exception to one of a CLOSED set of `IngestionFailureKind`s by type,
defaulting to `internal` for anything unrecognized — never by inspecting
`str(exc)`, which is exactly the raw text this module exists to keep out
of the persisted error. The activation-lost path does not raise an
exception at all (it is a `bool` return from `activate_version`'s CAS),
so the runner passes its `IngestionFailureKind` directly to `translate`
rather than an exception to guess from.

`translate` is the ONE entry point every `mark_job_failed(error=...)`
call site must use — `tests/invariants/test_job_errors_are_translated.py`
statically enforces this over every call site in `src/`, so a future
pipeline stage that stores `str(exc)` directly fails the build rather
than reintroducing this class of bug.
"""
from __future__ import annotations

from typing import Literal

# Plain string tags, not `enum.Enum` — same convention `api/errors.py`
# already uses for `AppError.code` ("bad_request", "forbidden", ...):
# a closed, typed set of stable identifiers without pulling in Enum
# machinery this codebase doesn't otherwise use for this kind of value.
_Kind = Literal[
    "injected_failure",
    "provider_unavailable",
    "content_unprocessable",
    "activation_lost",
    "internal",
    # TASK-0010 (contracts §11.1): the durable-job amendment's two new
    # closed-set members. `lease_expired` is written by the repository's
    # claim path itself (`claim_next_job`/`claim_job`), not by
    # `InlineIngestionRunner`'s catch, when a job's incremented `attempt`
    # exceeds `max_attempts` — there is no exception to classify, only a
    # kind to translate directly (same shape `activation_lost` already
    # uses). `unsupported_job_kind` is reserved for a worker that claims a
    # `source_sync`/`agent_sync` row before TASK-0015/0016 land.
    "lease_expired",
    "unsupported_job_kind",
    # TASK-0011 (contracts §12.3's closed `reason_kind` set). These five
    # are written to BOTH the HTTP error response (via the matching
    # `AppError` subclass in `api/errors.py`) and, for the four release-
    # path reasons, `knowledge_blobs`/`release_blob`'s
    # `knowledge_source.upload_refused` audit event — the same string
    # feeds both, so the audited `reason_kind` can never drift from the
    # message a caller actually saw.
    "upload_too_large",
    "storage_quota_exceeded",
    "length_required",
    "multipart_invalid",
    "blob_not_available",
    # TASK-0012 (contracts §13.4/ADR 0041 decision 7): the secure file-
    # processing amendment's eight new closed-set members. Each is
    # produced either by `parser_sandbox.ParseError.kind` /
    # `parser_policy.check_policy`'s returned `ParseError.kind` (parse_*,
    # content_*, unsupported_media_type, empty_extraction) or directly by
    # the train pipeline's scan stage (malware_flagged,
    # scanner_unavailable) — none of these carry parser text, a path, or
    # a traceback; `translate` renders exactly one static sentence per
    # kind, same as every other member of this closed set.
    "malware_flagged",
    "scanner_unavailable",
    "parse_timeout",
    "parse_limit_exceeded",
    "content_encrypted",
    "content_type_mismatch",
    "unsupported_media_type",
    "empty_extraction",
    # TASK-0014 (contracts §14.1-§14.5/ADR 0040): the URL security
    # kernel's refusal kinds, as a crawl job would persist them. Each is
    # produced by translating a `FetchRefused.kind`
    # (`ports/url_fetch.py`'s closed `FETCH_REFUSAL_KINDS`) through
    # `FETCH_REFUSAL_TO_FAILURE_KIND` below — by the exception's TYPED
    # attribute, exactly the way `parser_sandbox.ParseError.kind` is
    # already used, never by inspecting `str(exc)`. NINE members, not the
    # brief's seven: `fetch_refused_domain` exists because a seed URL
    # outside `allowed_domains` is a different failure from a redirect
    # that left them (the operator configured the first; a remote origin
    # chose the second), and `fetch_refused_url` because §14.5's
    # canonicalisation refusals (control character, unparseable host, bad
    # IDNA, malformed port) have no home among the other seven and must
    # not be mislabelled a scheme refusal.
    "fetch_refused_address",
    "fetch_refused_domain",
    "fetch_refused_redirect",
    "fetch_refused_port",
    "fetch_refused_scheme",
    "fetch_refused_userinfo",
    "fetch_refused_url",
    "fetch_timeout",
    "fetch_transport",
    # TASK-0015 (contracts §15.8/ADR 0042): the crawl's own closed
    # vocabulary, `CRAWL_FAILURE_KINDS` below. SIX members, in two groups
    # that are used in two different places and must not be confused:
    #
    #   page_fetch_failed / page_parse_failed / page_too_large  — PER-PAGE.
    #     These never fail a job. They are written into the claimed row's
    #     `progress.page_failures` entries, whose `error_kind` §15.8 fixes
    #     to exactly this vocabulary, and never passed to
    #     `mark_job_failed`.
    #   seed_fetch_failed / all_pages_failed / crawl_deadline_exceeded —
    #     SNAPSHOT-LEVEL. These are the three (and only three) conditions
    #     §15.8 lets fail a whole sync, so each one does reach
    #     `mark_job_failed`/`translate` and each has its own
    #     `USER_MESSAGES` sentence below.
    #
    # A per-page kind having a user message anyway is deliberate:
    # `translate` is total over `_Kind` and a partial table would turn a
    # future call site's mistake into a `KeyError` deep inside a crawl
    # rather than a harmless sentence.
    "page_fetch_failed",
    "page_parse_failed",
    "page_too_large",
    "seed_fetch_failed",
    "all_pages_failed",
    "crawl_deadline_exceeded",
]


class IngestionFailureKind:
    """Namespace of the closed set of `_Kind` string tags, for dotted
    access (`IngestionFailureKind.ACTIVATION_LOST`) the same way callers
    already reach for `AppError` subclasses' `.code`."""

    INJECTED_FAILURE: _Kind = "injected_failure"
    PROVIDER_UNAVAILABLE: _Kind = "provider_unavailable"
    CONTENT_UNPROCESSABLE: _Kind = "content_unprocessable"
    ACTIVATION_LOST: _Kind = "activation_lost"
    INTERNAL: _Kind = "internal"
    LEASE_EXPIRED: _Kind = "lease_expired"
    UNSUPPORTED_JOB_KIND: _Kind = "unsupported_job_kind"
    UPLOAD_TOO_LARGE: _Kind = "upload_too_large"
    STORAGE_QUOTA_EXCEEDED: _Kind = "storage_quota_exceeded"
    LENGTH_REQUIRED: _Kind = "length_required"
    MULTIPART_INVALID: _Kind = "multipart_invalid"
    BLOB_NOT_AVAILABLE: _Kind = "blob_not_available"
    MALWARE_FLAGGED: _Kind = "malware_flagged"
    SCANNER_UNAVAILABLE: _Kind = "scanner_unavailable"
    PARSE_TIMEOUT: _Kind = "parse_timeout"
    PARSE_LIMIT_EXCEEDED: _Kind = "parse_limit_exceeded"
    CONTENT_ENCRYPTED: _Kind = "content_encrypted"
    CONTENT_TYPE_MISMATCH: _Kind = "content_type_mismatch"
    UNSUPPORTED_MEDIA_TYPE: _Kind = "unsupported_media_type"
    EMPTY_EXTRACTION: _Kind = "empty_extraction"
    FETCH_REFUSED_ADDRESS: _Kind = "fetch_refused_address"
    FETCH_REFUSED_DOMAIN: _Kind = "fetch_refused_domain"
    FETCH_REFUSED_REDIRECT: _Kind = "fetch_refused_redirect"
    FETCH_REFUSED_PORT: _Kind = "fetch_refused_port"
    FETCH_REFUSED_SCHEME: _Kind = "fetch_refused_scheme"
    FETCH_REFUSED_USERINFO: _Kind = "fetch_refused_userinfo"
    FETCH_REFUSED_URL: _Kind = "fetch_refused_url"
    FETCH_TIMEOUT: _Kind = "fetch_timeout"
    FETCH_TRANSPORT: _Kind = "fetch_transport"
    # TASK-0015 (§15.8) — see the `_Kind` comment above for which of these
    # six are per-page and which are snapshot-level.
    PAGE_FETCH_FAILED: _Kind = "page_fetch_failed"
    PAGE_PARSE_FAILED: _Kind = "page_parse_failed"
    PAGE_TOO_LARGE: _Kind = "page_too_large"
    SEED_FETCH_FAILED: _Kind = "seed_fetch_failed"
    ALL_PAGES_FAILED: _Kind = "all_pages_failed"
    CRAWL_DEADLINE_EXCEEDED: _Kind = "crawl_deadline_exceeded"


# §15.8's closed `error_kind` vocabulary, verbatim: "`error_kind` is a
# member of the closed vocabulary `CRAWL_FAILURE_KINDS` =
# `{page_fetch_failed, page_parse_failed, page_too_large,
# seed_fetch_failed, all_pages_failed, crawl_deadline_exceeded}`".
#
# Defined HERE rather than in `knowledge/url_crawl.py` (which re-exports
# it, and which §15/the subtask brief name as its home for consumers)
# because the set and the translation table are the same closed set seen
# from two sides: a kind added to one without the other is exactly the
# drift `translate`'s totality exists to prevent. `url_crawl.py` is a
# pure-orchestration module under `knowledge/`; the closed error
# vocabulary belongs with the other closed error vocabularies.
CRAWL_FAILURE_KINDS: frozenset[str] = frozenset(
    {
        IngestionFailureKind.PAGE_FETCH_FAILED,
        IngestionFailureKind.PAGE_PARSE_FAILED,
        IngestionFailureKind.PAGE_TOO_LARGE,
        IngestionFailureKind.SEED_FETCH_FAILED,
        IngestionFailureKind.ALL_PAGES_FAILED,
        IngestionFailureKind.CRAWL_DEADLINE_EXCEEDED,
    }
)


# `FetchRefused.kind` (ports/url_fetch.py's FETCH_REFUSAL_KINDS) -> the
# persisted failure kind. A TOTAL map over that closed set, asserted so by
# `tests/api/test_safe_http_fetcher.py`'s sibling coverage: a kind added to
# the port without an entry here would otherwise surface as a KeyError deep
# inside a crawl job. Deliberately many-to-one — a user does not need to
# know WHICH malformed-URL rule refused their seed, only that it was
# refused and what to do about it; the precise kind stays on the exception
# for logs and tests.
FETCH_REFUSAL_TO_FAILURE_KIND: dict[str, _Kind] = {
    "control_character": IngestionFailureKind.FETCH_REFUSED_URL,
    "host": IngestionFailureKind.FETCH_REFUSED_URL,
    "idna": IngestionFailureKind.FETCH_REFUSED_URL,
    "scheme": IngestionFailureKind.FETCH_REFUSED_SCHEME,
    "userinfo": IngestionFailureKind.FETCH_REFUSED_USERINFO,
    "port": IngestionFailureKind.FETCH_REFUSED_PORT,
    "port_not_allowed": IngestionFailureKind.FETCH_REFUSED_PORT,
    "domain_not_allowed": IngestionFailureKind.FETCH_REFUSED_DOMAIN,
    "redirect_not_allowed": IngestionFailureKind.FETCH_REFUSED_REDIRECT,
    "too_many_redirects": IngestionFailureKind.FETCH_REFUSED_REDIRECT,
    "address_forbidden": IngestionFailureKind.FETCH_REFUSED_ADDRESS,
    "timeout": IngestionFailureKind.FETCH_TIMEOUT,
    "transport": IngestionFailureKind.FETCH_TRANSPORT,
}


class IngestionFailureInjected(RuntimeError):
    """Raised deliberately when `InlineIngestionRunner` is constructed
    with `fail_injected=True` (wired from `Settings.
    knowledge_ingestion_failure_injection`, refused outside
    `ENVIRONMENT=development|test` at `Settings` construction — see
    `api/config.py`'s module docstring). Caught by `run()` the same as
    any other pipeline-stage failure: this is the injectable seam a
    transport-failure journey (§10) selects, not a special code path.
    Lives here (not in `ingestion_runner.py`) so `errors.classify` can
    `isinstance`-check it without an import cycle; re-exported from
    `ingestion_runner` for the existing call sites that raise it."""


class EmbeddingProviderError(RuntimeError):
    """Raised by an `EmbeddingProvider` adapter (or its selection) when
    the embedding backend itself is unreachable or fails — distinct from
    a programming error in this codebase, so `classify` can map it to
    `provider_unavailable` instead of falling through to the generic
    `internal` message. Adapters that can genuinely fail against a real
    backend should raise this (or a subclass) rather than a bare
    `RuntimeError`."""


class CrawlFailedError(RuntimeError):
    """Base of the three SNAPSHOT-LEVEL crawl failures §15.8 admits.
    Raised by `knowledge/url_crawl.py`'s `run_source_sync` and classified
    here BY TYPE, exactly as `IngestionFailureInjected` above is — the
    crawl never hands `classify` a string to inspect.

    Defined in this module rather than in `url_crawl.py` for the same
    reason `IngestionFailureInjected`'s own docstring gives: `classify`
    must be able to `isinstance`-check these without importing the module
    that raises them, which would be a cycle (`url_crawl` imports this
    module for `translate`/`CRAWL_FAILURE_KINDS`).

    There is deliberately NO exception type for the three PER-PAGE kinds.
    A per-page failure is not an exception in this design — it is a
    recorded `PageOutcome` that the crawl carries forward, and giving it
    an exception type would invite a future call site to raise it and
    fail a whole snapshot on one bad page, which is precisely what §15.8
    forbids."""


class CrawlActivationLostError(CrawlFailedError):
    """The snapshot was built but the compare-and-swap on
    `active_version_id` was lost to a recovering claimant. Classified to
    the EXISTING `activation_lost` kind rather than a new one: it is the
    same event `train` already reports, reached by the same
    `activate_version` CAS, and §15.3 is explicit that no second
    activation path exists. A new kind here would tell a builder that a
    URL sync losing the race is a different thing from a text source
    losing it; it is not."""


class CrawlSeedFetchFailedError(CrawlFailedError):
    """§15.8 failure condition 1: the seed fetch failed, so there is
    nothing to crawl."""


class CrawlAllPagesFailedError(CrawlFailedError):
    """§15.8 failure condition 2: every ATTEMPTED page failed.

    "Every attempted page", not "`max_pages` failures occurred": a
    three-page site with `max_pages = 200` whose three pages all fail has
    failed completely, and scheduling it as a success because 3 < 200
    would be a silent corpus wipe on the next activation."""


class CrawlDeadlineExceededError(CrawlFailedError):
    """§15.8 failure condition 3: the job exceeded
    `KNOWLEDGE_CRAWL_WALL_CLOCK_S`."""


class ContentUnprocessableError(ValueError):
    """Raised by a `ChunkingStrategy` (or another content-parsing stage)
    when the source content itself cannot be turned into chunks —
    distinct from an internal `ValueError` (e.g. "no such source", "no
    such source version"), which is a program/data-integrity bug rather
    than a content problem, so `classify` does not treat `ValueError`
    itself as a signal."""


# One "what happened" sentence + one "what to do next" sentence, written
# for a builder (no jargon: no exception names, no env var names, no
# internal component names). CLOSED set — every kind above has exactly
# one entry; `translate`/`translate_kind` append "Support code: <request
# id>" so an operator can find the matching log line (§8).
USER_MESSAGES: dict[_Kind, str] = {
    IngestionFailureKind.INJECTED_FAILURE: (
        "This training run was stopped by a simulated failure for testing. "
        "No changes were made — you can try training again."
    ),
    IngestionFailureKind.PROVIDER_UNAVAILABLE: (
        "The service that turns your content into searchable knowledge was unavailable "
        "during training. Wait a moment and try training again."
    ),
    IngestionFailureKind.CONTENT_UNPROCESSABLE: (
        "This source's content could not be processed for training. "
        "Check the content, then edit it and try training again."
    ),
    IngestionFailureKind.ACTIVATION_LOST: (
        "Training finished, but the previous version changed before this one could take over. "
        "Try training again."
    ),
    IngestionFailureKind.INTERNAL: (
        "Something went wrong while training this source. "
        "Try again, and contact support if it keeps happening."
    ),
    IngestionFailureKind.LEASE_EXPIRED: (
        "Training was interrupted and could not be completed after several attempts. "
        "Try training again."
    ),
    IngestionFailureKind.UNSUPPORTED_JOB_KIND: (
        "This job type is not yet supported by this deployment. "
        "Try again later, and contact support if it keeps happening."
    ),
    # TASK-0011 (§12.3/§12.9): upload refusal messages. Written for the
    # HTTP caller, not a builder watching a job — no exception names, no
    # header names, no internal component names.
    IngestionFailureKind.UPLOAD_TOO_LARGE: (
        "This file is larger than the maximum upload size allowed. "
        "Try again with a smaller file."
    ),
    IngestionFailureKind.STORAGE_QUOTA_EXCEEDED: (
        "This workspace has reached its storage limit. "
        "Free up space or contact your workspace admin, then try again."
    ),
    IngestionFailureKind.LENGTH_REQUIRED: (
        "This upload request is missing its content length, which is required before it can "
        "be accepted. Try uploading again."
    ),
    IngestionFailureKind.MULTIPART_INVALID: (
        "This upload could not be read as a valid file upload. Try uploading again."
    ),
    IngestionFailureKind.BLOB_NOT_AVAILABLE: (
        "This file is not currently available. Try again in a moment, and contact support if "
        "it keeps happening."
    ),
    # TASK-0012 (§13.4/§13.8): file-processing failure messages, written
    # for a builder watching a train job (no exception names, no
    # component names, no parser output).
    IngestionFailureKind.MALWARE_FLAGGED: (
        "This file was flagged by malware scanning and could not be trained. "
        "Remove it and upload a different file."
    ),
    IngestionFailureKind.SCANNER_UNAVAILABLE: (
        "The malware scanner was unavailable during training. "
        "Wait a moment and try training again."
    ),
    IngestionFailureKind.PARSE_TIMEOUT: (
        "This file took too long to process and training was stopped. "
        "Try again with a smaller or simpler file."
    ),
    IngestionFailureKind.PARSE_LIMIT_EXCEEDED: (
        "This file exceeds a processing limit (size, page count, or extracted content). "
        "Try again with a smaller file."
    ),
    IngestionFailureKind.CONTENT_ENCRYPTED: (
        "This file is password-protected or encrypted and could not be processed. "
        "Upload an unencrypted version and try again."
    ),
    IngestionFailureKind.CONTENT_TYPE_MISMATCH: (
        "This file's contents do not match its declared type and could not be processed. "
        "Check the file and try uploading it again."
    ),
    IngestionFailureKind.UNSUPPORTED_MEDIA_TYPE: (
        "This file type is not supported for training. "
        "Upload a supported file type and try again."
    ),
    IngestionFailureKind.EMPTY_EXTRACTION: (
        "No usable text could be extracted from this file. "
        "Check the file's contents and try uploading it again."
    ),
    # TASK-0014 (§14.1-§14.5): crawl refusal messages, written for a
    # builder watching a sync job. None of them names an IP address, a
    # port number, a redirect target or the credential portion of a URL —
    # a refusal must never echo a resolved private address or userinfo
    # back to a user (§14.2), and a message that did would turn the
    # refusal itself into the network probe it exists to prevent.
    IngestionFailureKind.FETCH_REFUSED_ADDRESS: (
        "This web address points somewhere that cannot be fetched from this service. "
        "Use a publicly reachable address and try again."
    ),
    IngestionFailureKind.FETCH_REFUSED_DOMAIN: (
        "This web address is not one of the sites this source is allowed to crawl. "
        "Add the site to the allowed list or use an address on an allowed site, then try again."
    ),
    IngestionFailureKind.FETCH_REFUSED_REDIRECT: (
        "This page redirected somewhere this source is not allowed to follow, or redirected too "
        "many times. Use the address the page ends up at, then try again."
    ),
    IngestionFailureKind.FETCH_REFUSED_PORT: (
        "This web address uses a port this source is not allowed to connect to. "
        "Use the site's standard address and try again."
    ),
    IngestionFailureKind.FETCH_REFUSED_SCHEME: (
        "This web address is not an http or https address and cannot be fetched. "
        "Use an http or https address and try again."
    ),
    IngestionFailureKind.FETCH_REFUSED_USERINFO: (
        "This web address carries a username or password in it, which is never fetched. "
        "Remove it from the address and try again."
    ),
    IngestionFailureKind.FETCH_REFUSED_URL: (
        "This web address could not be read as a valid address. "
        "Check it for typos and try again."
    ),
    IngestionFailureKind.FETCH_TIMEOUT: (
        "This site took too long to respond and the fetch was stopped. "
        "Wait a moment and try again."
    ),
    IngestionFailureKind.FETCH_TRANSPORT: (
        "This site could not be reached. "
        "Check the address, wait a moment, and try again."
    ),
    # TASK-0015 (§15.8): crawl failure messages, written for a builder
    # watching a sync job. Like the §14 messages above, none of them names
    # an address, a port, a redirect target or an exception — a per-page
    # message that echoed the address a hostname resolved to would hand
    # back exactly the network information §14.2 withholds.
    IngestionFailureKind.PAGE_FETCH_FAILED: (
        "One of this site's pages could not be fetched, so it was left out of this sync. "
        "The rest of the site was synced; check that the page is reachable and try again."
    ),
    IngestionFailureKind.PAGE_PARSE_FAILED: (
        "No usable text could be read from one of this site's pages, so it was left out of "
        "this sync. The rest of the site was synced."
    ),
    IngestionFailureKind.PAGE_TOO_LARGE: (
        "One of this site's pages is larger than the maximum page size allowed, so it was "
        "left out of this sync. The rest of the site was synced."
    ),
    IngestionFailureKind.SEED_FETCH_FAILED: (
        "The starting page of this site could not be fetched, so there was nothing to sync. "
        "Check that the address is correct and reachable, then try again."
    ),
    IngestionFailureKind.ALL_PAGES_FAILED: (
        "Every page of this site failed to sync, so the previous version is still being used. "
        "Check that the site is reachable, then try again."
    ),
    IngestionFailureKind.CRAWL_DEADLINE_EXCEEDED: (
        "This site took too long to sync and the run was stopped, so the previous version is "
        "still being used. Reduce the number of pages to crawl, then try again."
    ),
}


def classify(exc: BaseException) -> _Kind:
    """Type-based dispatch only — never inspects `str(exc)`. Anything not
    recognized here is `internal`, which is always safe (it names
    nothing about the failure)."""
    if isinstance(exc, IngestionFailureInjected):
        return IngestionFailureKind.INJECTED_FAILURE
    if isinstance(exc, EmbeddingProviderError):
        return IngestionFailureKind.PROVIDER_UNAVAILABLE
    if isinstance(exc, ContentUnprocessableError):
        return IngestionFailureKind.CONTENT_UNPROCESSABLE
    # TASK-0015 (§15.8): the three snapshot-level crawl failures, matched
    # by TYPE like every branch above. Checked before the generic fallback
    # and each against its own class (not against `CrawlFailedError` plus
    # an attribute) so adding a fourth condition cannot silently inherit
    # a third one's message.
    if isinstance(exc, CrawlActivationLostError):
        return IngestionFailureKind.ACTIVATION_LOST
    if isinstance(exc, CrawlSeedFetchFailedError):
        return IngestionFailureKind.SEED_FETCH_FAILED
    if isinstance(exc, CrawlAllPagesFailedError):
        return IngestionFailureKind.ALL_PAGES_FAILED
    if isinstance(exc, CrawlDeadlineExceededError):
        return IngestionFailureKind.CRAWL_DEADLINE_EXCEEDED
    return IngestionFailureKind.INTERNAL


def translate(exc_or_kind: BaseException | _Kind, request_id: str) -> str:
    """The persisted `IngestionJob.error` text — the ONE function every
    `mark_job_failed(error=...)` call site must route through (enforced
    statically, see module docstring). Accepts either an exception
    (classified via `classify`, for the runner's single catch) or one of
    `IngestionFailureKind`'s string tags directly (for the
    activation-lost branch, which has no exception to classify). Always
    ends with "Support code: <request_id>" so an operator can find the
    matching `logger.exception(..., extra={"request_id": request_id})`
    line."""
    kind = exc_or_kind if isinstance(exc_or_kind, str) else classify(exc_or_kind)
    return f"{USER_MESSAGES[kind]} Support code: {request_id}"
