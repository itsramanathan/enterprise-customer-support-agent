"""Typed environment-variable contract for the application API (Phase 0,
`.harness/product_build_memory.md` §6). Every value the process needs comes
through `Settings`; nothing reads `os.environ` anywhere else in `api/`.

`Settings` is also the ONE place that resolves the database endpoint (fix 08,
closing the remainder of D5 and review point #4). `tools/harness/gate.py`,
`tests/api/conftest.py`, and everything else that used to guess at a DSN now
import `Settings` and read `.database_url`/`.database_fingerprint` instead of
maintaining a second resolver. Precedence, highest first:

  1. explicit constructor argument (`Settings(database_url=...)`)
  2. process environment (`DATABASE_URL`, `POSTGRES_PORT`)
  3. repo-root `.env` (resolved from this file's location via `__file__`, so
     it is found the same way regardless of the process's CWD — `pytest` run
     from a subdirectory sees the same file `docker-compose.yml` and
     `e2e/playwright.config.ts` do)
  4. compose defaults (`COMPOSE_POSTGRES_DEFAULTS`) with `POSTGRES_PORT`
     substituted into the published host port

`e2e/fixtures.ts` keeps its own TypeScript copy of the compose defaults (a
second language can't import this module), but
`tests/invariants/test_database_resolver_parity.py` parses the TS default DSN
template and asserts it renders identically to `COMPOSE_POSTGRES_DEFAULTS`
here, so the two copies cannot drift silently.

Env vars:
  ENVIRONMENT             development | test | staging | production (default: development)
  DATABASE_URL            Plain PostgreSQL DSN, e.g. postgresql://user:pass@host:5432/db.
                           Unset: filled from COMPOSE_POSTGRES_DEFAULTS with POSTGRES_PORT applied
                           (see precedence above).
  POSTGRES_PORT           Host port docker-compose.yml publishes postgres on (default: 5432).
                           Only consulted when DATABASE_URL is unset at every higher precedence
                           level — an explicit DATABASE_URL is never rewritten to use this port.
  REDIS_URL               Redis DSN, e.g. redis://host:6379/0 (default: redis://localhost:6379/0)
  CORS_ALLOWED_ORIGINS    Comma-separated origins (default: http://localhost:3000,http://localhost:5173)
  SESSION_SECRET          HMAC-SHA256 signing secret for `ecsa_session` (spec §1), minimum 32
                           chars. Missing or short => session issue/verify both refuse (fail
                           closed, INV-SEC-0001). No default: this must be set explicitly.
  DEFAULT_AGENT_MODEL_ID   Model id an agent's config draft/defaults fall back to when nothing
                           has been chosen yet (spec §6). No fallback literal in source, same
                           fail-closed discipline as SESSION_SECRET: unset => draft
                           materialization and the `defaults` payload refuse rather than
                           substitute a guess. Value must be a model id from
                           ClaudeReference/model-routing.md.
  DATABASE_POOL_MIN_SIZE   Lower bound on `api/main.py`'s lifespan-managed `asyncpg.Pool`
                           (default: 0 — pool CREATION must never touch the network; liveness
                           must never depend on anything external, same reasoning as
                           `main.py`'s module docstring). `asyncpg.create_pool(...)` call sites
                           take this from `Settings`, never a literal (TASK-0004 follow-up;
                           `tests/invariants/test_pool_size_config_boundary.py` enforces it).
  DATABASE_POOL_MAX_SIZE   Upper bound on the same pool (default: 10). Must be a positive
                           integer, and must be >= DATABASE_POOL_MIN_SIZE — both refused at
                           construction (fail closed, same as SESSION_SECRET's shape, though
                           this one raises rather than silently disabling a feature: a
                           misconfigured pool size has no safe degraded mode to fall back to).
  KNOWLEDGE_EMBEDDING_PROVIDER  Selects the `EmbeddingProvider` adapter (TASK-0004 c1,
                           `docs/specs/phase2-contracts.md` §3). Default: "deterministic" — the
                           ONLY adapter this slice ships. Deliberately defaulted rather than
                           left unset (unlike SESSION_SECRET/DEFAULT_AGENT_MODEL_ID): the
                           contract's "unset -> refuse to start" reading would otherwise break
                           every one of `create_app()`'s ~14 pre-existing test call sites
                           outside this task's fence. `adapters/knowledge/
                           embedding_deterministic.py`'s `select_embedding_provider` still
                           refuses (raises `UnknownEmbeddingProviderError`) for `None` or any
                           value other than "deterministic" — that is where "unknown -> refuse"
                           is actually proven, wired into `create_app` the same way
                           `select_identity_provider` is.
  KNOWLEDGE_CHUNK_WINDOW_CHARS   Fixed-window chunking size in chars (default: 800, §2).
  KNOWLEDGE_CHUNK_OVERLAP_CHARS  Fixed-window chunking overlap in chars (default: 100, §2).
                           Must be non-negative and strictly less than
                           KNOWLEDGE_CHUNK_WINDOW_CHARS (fail closed at construction).
  KNOWLEDGE_MAX_CONTENT_CHARS    Max chars a text-source version's content may hold (default:
                           200_000, §1).
  KNOWLEDGE_PREVIEW_MAX_LIMIT    Max `limit` accepted by the retrieval-preview route (default:
                           20, §4).
  KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS  TASK-0013 (§17.1): how many chars of a version's extracted
                           text `GET .../sources/{sid}/preview?which=latest|active` returns
                           (default: 2000). The response also carries `char_count`, the length
                           of the FULL stored text, and `truncated = char_count > this`. Must be
                           positive AND `<=` KNOWLEDGE_MAX_CONTENT_CHARS (fail closed) — a cap
                           above the ceiling on stored content could never bind, so accepting it
                           would silently promise a preview larger than any version can hold.
                           §17.1 forbids this value appearing as a literal at the call site;
                           `tests/api/test_config_defaults_drift.py` pins it against
                           `.env.example` and this docstring.
  KNOWLEDGE_INGESTION_FAILURE_INJECTION  Dev/test-only seam: when true,
                           `adapters/knowledge/ingestion_runner.py`'s
                           `InlineIngestionRunner` deliberately raises before doing any
                           work, so a caller can exercise §2's "failed job leaves the
                           previous version serving" path without needing a real
                           chunking/embedding failure — this is what a later e2e
                           transport-failure journey (§10) selects. Default: false.
                           Fail-closed the same shape as
                           `adapters.platform.identity.select_identity_provider`'s
                           production refusal: `true` outside `ENVIRONMENT=development|test`
                           refuses at `Settings` construction rather than silently running a
                           test-only failure seam in staging/production.
  KNOWLEDGE_JOB_LEASE_SECONDS     TASK-0010 (`docs/specs/phase2-contracts.md` §11.3): how long a
                           worker's claim on an `ingestion_jobs` row is valid before a second
                           claimant may recover it (default: 60). Must be positive AND strictly
                           greater than KNOWLEDGE_JOB_HEARTBEAT_SECONDS below (fail closed at
                           construction) — a lease no longer than the heartbeat interval could
                           expire between two heartbeats even when the worker is healthy.
  KNOWLEDGE_JOB_HEARTBEAT_SECONDS  How often a worker renews its lease while a job runs
                           (default: 10). Must be positive.
  KNOWLEDGE_JOB_MAX_ATTEMPTS      Attempts an `ingestion_jobs` row is stamped with at enqueue time
                           (default: 3) before a worker recovering an expired lease marks it
                           `failed` with `failure_kind='lease_expired'` instead of re-running it.
                           Must be positive. `migrations/versions/0008_ingestion_jobs_durable.py`'s
                           backfill of pre-existing rows uses its own documented constant, kept
                           from drifting against this default by
                           `tests/api/test_config_defaults_drift.py`.
  KNOWLEDGE_WORKER_POLL_SECONDS   Idle sleep between empty claim attempts for the
                           `enterprise_support_agent.knowledge.ingestion_worker` compose service
                           (default: 1.0). A float, unlike the three integers above — sub-second
                           polling is a legitimate choice at this deployment's volume. Must be
                           positive.
  KNOWLEDGE_JOB_QUEUE      TASK-0010 group (b2), in-task revision of migration 0008
                           (`docs/specs/phase2-contracts.md` §11.1/§11.3): the queue this
                           process enqueues into / claims from (default: "default"). Must be
                           non-empty (fail closed at construction, same discipline as the other
                           `_validate_knowledge_job_execution` fields) — an empty queue name
                           could otherwise silently match Postgres's `''` and defeat the
                           isolation this column exists for. Infra tests use a per-test queue
                           name so a live compose `worker` can never claim a test's fixture
                           jobs out from under it (the defect this revision fixes).
  KNOWLEDGE_JOB_EXECUTION  TASK-0010 group (c) (`docs/specs/phase2-contracts.md` §11.3):
                           "inline" | "worker" (default: "inline"). Selects whether `POST
                           .../train` hosts the ingestion pipeline in-request ("inline", this
                           slice's original binding) or only enqueues and returns 202 with no
                           runner construction ("worker", the durable-job shape group (b)/(b2)
                           built). Fail closed at construction, same discipline as
                           `knowledge_ingestion_failure_injection`: "inline" is REFUSED unless
                           `ENVIRONMENT` is development|test (a production process must never
                           silently fall back to hosting the pipeline synchronously in-request);
                           "worker" is accepted in every environment; any other value refuses.
                           `docker-compose.yml` sets this to "worker" explicitly for `app`,
                           `worker`, and `scheduler`.
  KNOWLEDGE_SYNC_DUE_AT    TASK-0010 group (c) (`docs/specs/phase2-contracts.md` §11.4):
                           "HH:MM" in UTC (default: "02:00") — the compose `scheduler`
                           service's daily firing time for `enterprise_support_agent.knowledge.
                           sync_scheduler`. Fail closed at construction: must match `HH:MM`
                           with a zero-padded two-digit hour (00-23) and minute (00-59) — "2:00"
                           (unpadded), "0200" (no colon), "25:00" (out of range), and "" are all
                           refused.
  EMBEDDING_DIMENSIONS     Width of the `knowledge_chunks.embedding` vector column (default:
                           64, TASK-0004, `docs/specs/phase2-contracts.md` §3). A migration
                           cannot import this module (dependency-direction rule, migration
                           0004's docstring), so `migrations/versions/0007_knowledge_chunks_
                           pgvector.py` declares the same value as a literal; the two are kept
                           from drifting by `tests/api/test_embedding_dimensions_drift.py`,
                           which compares this field's *default* (not a live-configured
                           value) against the migration's DDL. Only the deterministic
                           embedding provider (§3) exists in this slice, so this is not yet
                           read at runtime by anything — it exists for the drift test and for
                           the real-provider adapter group (c) introduces.

  KNOWLEDGE_BLOB_ROOT      TASK-0011 (`docs/specs/phase2-contracts.md` §12.2/§12.8): filesystem root
                           the local `BlobStore` adapter stores objects under (default:
                           "./var/blobs"). No validation happens here — the adapter (out of this
                           module's fence) creates the directory `0700` and refuses at ITS OWN
                           construction if the root is or resolves through a symlink; `Settings`
                           only carries the configured path string.
  KNOWLEDGE_UPLOAD_MAX_BYTES     TASK-0011 (§12.3/§12.8): the largest `Content-Length`/streamed
                           body an upload route accepts (default: 26_214_400 = 25 MiB). Must be
                           positive (fail closed at construction, same discipline as every other
                           limit in this module).
  KNOWLEDGE_STORAGE_QUOTA_BYTES  TASK-0011 (§12.1/§12.8): the default `workspace_storage.quota_bytes`
                           a workspace's row is created with on first reserve (default:
                           1_073_741_824 = 1 GiB). Must be positive AND `>=`
                           KNOWLEDGE_UPLOAD_MAX_BYTES (fail closed) — a quota smaller than the
                           largest single upload could never be satisfied by any upload at all.
  KNOWLEDGE_FILENAME_MAX_CHARS   TASK-0011 (§12.6/§12.8): the cap `adapters/knowledge/
                           filenames.py::normalise_filename` (out of this module's fence) applies
                           after stripping control characters and collapsing whitespace (default:
                           200). Must be positive.
  KNOWLEDGE_BLOB_RECONCILE_QUEUE  TASK-0011 (§12.4/§12.8): read by ENQUEUERS ONLY (app, scheduler,
                           the CLI) — the queue name they insert a `blob_reconcile` row into (default:
                           "blob_reconcile"). A worker process claims from KNOWLEDGE_JOB_QUEUE, never
                           from this field; the compose `reconciler` service is a plain worker whose
                           KNOWLEDGE_JOB_QUEUE is set to this value, so the two legitimately coincide
                           in that one process. Must be non-empty (fail closed), same discipline as
                           knowledge_job_queue's own emptiness check. (In-task revision 2026-08-28: an
                           earlier "!= knowledge_job_queue" rule was withdrawn — it made the
                           reconciler itself unsatisfiable, since ITS OWN KNOWLEDGE_JOB_QUEUE is this
                           value by design.)
  KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS  TASK-0011 (§12.4/§12.8): how often
                           `knowledge.sync_scheduler` enqueues a `blob_reconcile` row (default:
                           300). Must be positive.
  KNOWLEDGE_BLOB_ORPHAN_AGE_SECONDS  TASK-0011 (§12.4/§12.8): how old a `reserved`/`written`
                           `knowledge_blobs` row must be before the reconciler releases it
                           (default: 3600). Must be strictly GREATER than
                           knowledge_job_lease_seconds (fail closed) — an orphan age no longer
                           than a worker's own lease could let the reconciler release an in-flight
                           upload's reservation while a lease-holding worker (or the inline host)
                           is still mid-stream.

  KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES  TASK-0012 (§13.3/§13.7, ADR 0041 decision 3): the total
                           decompressed size a ZIP-family upload (DOCX/XLSX/ZIP) may sum to before
                           `parser_policy.py` refuses it `parse_limit_exceeded` (default:
                           209_715_200 = 200 MiB). Must be positive.
  KNOWLEDGE_PARSE_MAX_PAGES       TASK-0012 (§13.3/§13.7): the page-count ceiling
                           `parser_sandbox.py`'s child enforces for paginated formats (PDF)
                           (default: 500). Must be positive.
  KNOWLEDGE_PARSE_MAX_CHARS       TASK-0012 (§13.2/§13.7): the max chars the parser child reads
                           from its own output pipe before the parent stops reading (default:
                           200_000 = KNOWLEDGE_MAX_CONTENT_CHARS' own default). Must be positive
                           AND `<=` KNOWLEDGE_MAX_CONTENT_CHARS (fail closed) — parsed text this
                           module hands the repository can never exceed what the version row's
                           `content` column is itself capped to. §13.7 was amended 2026-08-29 to
                           state this default explicitly as "= KNOWLEDGE_MAX_CONTENT_CHARS'
                           default (200000)" rather than an independent literal, after the
                           original literal (2_000_000) proved to violate this very field's own
                           `<=` invariant against KNOWLEDGE_MAX_CONTENT_CHARS' pre-existing
                           (TASK-0004) default.
  KNOWLEDGE_PARSE_TIMEOUT_S       TASK-0012 (§13.3/§13.7, ADR 0041 decision 2): wall-clock seconds
                           `parser_sandbox.py` waits for the child before killing and reaping it
                           (default: 30, per §13.7 as amended 2026-08-29). Must be positive AND
                           strictly LESS THAN KNOWLEDGE_JOB_LEASE_SECONDS (fail closed) — a parse
                           allowed to run as long as (or longer than) the job's own lease could let
                           the lease expire, and a second claimant start a redundant parse, while
                           the first child is still legitimately running. §13.7's original literal
                           text stated 60, coinciding exactly with KNOWLEDGE_JOB_LEASE_SECONDS' own
                           pre-existing (TASK-0010) default of 60 and violating this field's strict
                           "<" invariant at construction; the amendment settled on 30 as a
                           shippable real-world default (2 was rejected as "not a shippable
                           default" even though it satisfied the invariant). Several pre-existing
                           tests outside this task's original fence
                           (`tests/api/test_ingestion_worker.py`, `tests/api/test_blob_reconciler.py`
                           [imported into `test_blob_reconciler_proofs.py`],
                           `tests/api/test_knowledge_config_fields.py`) construct `Settings` with
                           `knowledge_job_lease_seconds` as low as 3 (for fast test execution) —
                           those now pass an explicit `knowledge_parse_timeout_s` override (1)
                           rather than pulling the shippable default down to accommodate them.
  KNOWLEDGE_PARSE_MEMORY_MB       TASK-0012 (§13.3/§13.7, ADR 0041 decision 2): the `RLIMIT_AS`
                           ceiling (megabytes) `parser_sandbox.py` sets in the child before any
                           parser library is imported (default: 512). Must be positive.
  KNOWLEDGE_MALWARE_SCANNER       TASK-0012 (§13.5/§13.7, ADR 0041 decision 4): selects the
                           `MalwareScanner` adapter (`adapters/knowledge/malware_scanner_*.py`) —
                           "none" | "clamd" (default: "none"). Fail closed at construction: any
                           other value refuses, and "none" outside ENVIRONMENT=development|test is
                           itself refused unless KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY=skip is
                           explicit — a production process must never silently skip malware
                           scanning without an operator saying so on purpose.
  KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY  TASK-0012 (§13.5/§13.7): "refuse" | "skip" (default:
                           "refuse") — how the worker treats a `ScannerUnavailable` engine (or,
                           per KNOWLEDGE_MALWARE_SCANNER's own entry above, how it licenses
                           "none" outside development|test). "refuse" fails the job
                           `scanner_unavailable`; "skip" proceeds with `ScanStatus.SKIPPED`. Fail
                           closed: any other value refuses at construction.
  KNOWLEDGE_CLAMD_HOST / KNOWLEDGE_CLAMD_PORT  TASK-0012 (§13.5/§13.7): the `clamd` daemon's TCP
                           endpoint the `clamd` adapter's INSTREAM connection targets (defaults:
                           "clamd" / 3310 — docker-compose.yml's `clamd` profile service name and
                           published port). Read only when KNOWLEDGE_MALWARE_SCANNER=clamd. Host
                           must be non-empty; port must be positive (fail closed at construction).
  KNOWLEDGE_CLAMD_TIMEOUT_S       TASK-0012 (§13.5/§13.7): the socket timeout (seconds) the
                           `clamd` adapter passes to `socket.create_connection`/`settimeout` for
                           both its INSTREAM and VERSION connections (default: 30). Must be
                           positive (fail closed at construction).
  KNOWLEDGE_PARSE_MEMORY_ENFORCEMENT  TASK-0012 (§13.3 memory enforcement policy, in-task
                           revision 2026-08-29 — group (c)'s own dev host proved the plan's
                           "RLIMIT_AS works on macOS" premise false: this repo's arm64/Darwin
                           25.6.0 dev host refuses to lower RLIMIT_AS OR RLIMIT_DATA to any finite
                           value, even in a fresh minimal subprocess with both already at
                           RLIM_INFINITY): "rlimit" | "none" (default: "rlimit"). "rlimit" is
                           `parser_sandbox.py`'s existing behaviour — the child installs
                           `RLIMIT_AS`, falling back to `RLIMIT_DATA` (a real, honored limit on
                           this worker's actual Linux/compose target), and fails the parse
                           `internal` if NEITHER installs; RLIMIT_CPU and the wall-clock kill are
                           ALWAYS applied regardless of this setting. "none" skips the memory
                           rlimit attempt entirely — for local development on a host that cannot
                           enforce one, NEVER for production. Fail closed at construction, with NO
                           skip-style escape hatch (unlike KNOWLEDGE_MALWARE_SCANNER's `none`+
                           `unavailable_policy=skip` pairing): any value other than "rlimit"/
                           "none" refuses, and "none" is refused OUTRIGHT outside
                           ENVIRONMENT=development|test — production must always enforce a memory
                           ceiling, with no operator override.

  KNOWLEDGE_CRAWL_USER_AGENT      TASK-0014 (§14.7/§14.10, ADR 0040): the crawler's User-Agent
                           product token (default: "EnterpriseSupportAgent-Crawler/1.0"). Must be
                           non-empty (fail closed at construction). The string actually sent is
                           f"{user_agent} (+{contact})", built by
                           `adapters/knowledge/safe_http_fetcher.py`'s `crawl_user_agent` — never
                           assembled at a call site.
  KNOWLEDGE_CRAWL_CONTACT         TASK-0014 (§14.7/§14.10): the contact address the User-Agent
                           advertises (no default). REQUIRED to be non-empty before any fetch —
                           "an unattributed crawler with no way to be contacted is what gets a
                           netblock banned" (§14.7). Enforced at `crawl_user_agent`, which every
                           fetcher construction routes through, NOT at `Settings` construction as
                           §14.10's literal text says: this repo's `.env` does not set the
                           variable and a required field would make every `Settings()` call site
                           in the suite raise — the same documented deviation
                           `tests/api/test_knowledge_config_fields.py`'s docstring records for
                           KNOWLEDGE_EMBEDDING_PROVIDER. See
                           `tests/api/test_url_fetch_settings.py`.
  KNOWLEDGE_CRAWL_MAX_REDIRECTS   TASK-0014 (§14.4/§14.10): the redirect-hop ceiling a crawl
                           policy carries (default: 5). Must be 1..5 — refused outside that
                           range, never clamped: a clamped 50 would silently run a 5-hop policy
                           while its operator believed otherwise.
  KNOWLEDGE_CRAWL_MAX_BODY_BYTES  TASK-0014 (§14.10): the response body a fetch reads before it
                           is capped and the result marked truncated (default: 10_485_760 =
                           10 MiB). Must be positive — a crawler that reads an unbounded body
                           from a host it does not control has no memory bound at all. Over the
                           cap is a TRUNCATION here, unlike §14.8's decompression cap, which is a
                           refusal.
  KNOWLEDGE_CRAWL_CONNECT_TIMEOUT_S / KNOWLEDGE_CRAWL_READ_TIMEOUT_S  TASK-0014 (§14.10): the
                           connect and per-read timeouts (seconds) the fetcher and its socket
                           connector are constructed with (defaults: 10 / 20). Both must be
                           positive. Passed in explicitly (EXP-0013's seam rule), never read as a
                           module-level default inside the fetch loop.
  KNOWLEDGE_CRAWL_SITEMAP_MAX_DEPTH  TASK-0014 (§14.8/§14.10): how deep a sitemap index may
                           recurse (default: 2). Must be 1..2. Declared here by TASK-0014.4 and
                           read by the sitemap reader (TASK-0014.5). Sitemap gzip reuses
                           KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES above rather than declaring a
                           second cap for the same class of defect (§14.8).

  KNOWLEDGE_EMBEDDING_BASE_URL  TASK-0015 (§15.10/§15.11, DEC-04): the OpenAI-compatible
                           embeddings endpoint the `openai_compatible` adapter dials — either a
                           hosted API or a local model server on the same network, which is why
                           the provider name is capability-shaped rather than vendor-shaped. NO
                           DEFAULT, and no literal for it exists anywhere under `src/` (home
                           CLAUDE.md's "no hardcoded model IDs" rule, extended by DEC-04 to the
                           base URL and key;
                           `tests/api/test_embedding_provider_selection.py` proves it by scanning
                           the adapter modules' own string constants). REQUIRED when
                           KNOWLEDGE_EMBEDDING_PROVIDER="openai_compatible" — refused at
                           `Settings` construction if unset, not at the first embed, because a
                           deployment that only discovers its embedding backend is unconfigured
                           when the first document is ingested has already accepted the document.
  KNOWLEDGE_EMBEDDING_MODEL  TASK-0015 (§15.10/§15.11, DEC-04): the model identifier sent as the
                           request's `model` field. No default, same rules and same refusal as
                           KNOWLEDGE_EMBEDDING_BASE_URL. NOTE the width constraint: the vector
                           this model returns must be exactly EMBEDDING_DIMENSIONS wide (64,
                           pinned to migration 0007's `vector(64)`), and a wider one — 1536 is a
                           common default — is refused by the adapter rather than truncated.
  KNOWLEDGE_EMBEDDING_API_KEY  TASK-0015 (§15.10/§15.11, DEC-04): the bearer token for that
                           endpoint. No default, same refusal. Never logged, never echoed in an
                           exception message, and redacted in the adapter's `__repr__` — nothing
                           in this codebase logs a `Settings` instance, and the adapter holds the
                           key in a private attribute rather than a dataclass field for that
                           reason.
  KNOWLEDGE_EMBEDDING_TIMEOUT_S  TASK-0015 (§15.10): the timeout the embeddings client is
                           constructed with (default: 30.0). Must be positive — an unbounded wait
                           on a third-party endpoint stalls the ingestion worker's lease.
  KNOWLEDGE_EMBEDDING_BATCH_SIZE  TASK-0015 (§15.10): how many chunk texts go in one embeddings
                           request (default: 32). Must be 1..256 — refused outside that range,
                           never clamped.
  KNOWLEDGE_CRAWL_CONCURRENCY     TASK-0015 (§15.10): how many pages a single URL-source sync
                           fetches at once (default: 4). Must be 1..16 — refused outside that
                           range, never clamped to the nearest legal value: a clamped 500 would
                           run a 16-way crawl while its operator believed otherwise, and a crawl
                           budget nobody can read off the config is not a budget.
  KNOWLEDGE_CRAWL_PER_HOST        TASK-0015 (§15.10): the per-origin slice of that concurrency
                           (default: 1). Must be 1..4 AND <= KNOWLEDGE_CRAWL_CONCURRENCY (fail
                           closed) — a per-host cap above the global cap could never bind, so
                           accepting it would promise a politeness limit the scheduler cannot
                           honour.
  KNOWLEDGE_CRAWL_PAGE_ATTEMPTS   TASK-0015 (§15.10): how many times one page is retried before
                           the sync records it failed (default: 3). Must be 1..5.
  KNOWLEDGE_CRAWL_WALL_CLOCK_S    TASK-0015 (§15.10): the wall-clock ceiling on a single URL-source
                           sync (default: 1800), i.e. 30 minutes. Must be positive — a crawl with
                           no deadline holds its job lease indefinitely.
  KNOWLEDGE_CRAWL_MAX_PAGES       TASK-0015 (§15.10): the page ceiling for a single sync
                           (default: 200). Must be 1..2000.

The ONLY model identifiers that live here are DEFAULT_AGENT_MODEL_ID and
KNOWLEDGE_EMBEDDING_MODEL above, both env-resolved and both unset by default.
Any model id a later phase needs resolves through this module the same way —
never a string literal at the call site.
"""
from __future__ import annotations

import hashlib
import re
from enum import Enum
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# api/config.py -> api/ -> enterprise_support_agent/ -> src/ -> repo root.
# Absolute, computed from this file's own location rather than the process's
# CWD, so `pytest` (or anything else) run from any directory resolves the
# same repo-root `.env` docker-compose.yml and e2e/playwright.config.ts read.
REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = REPO_ROOT / ".env"

# The literal user/password/db docker-compose.yml's postgres service
# declares. One constant: gate.py and this module both render a DSN from it
# rather than each holding their own copy of the same string.  e2e/fixtures.ts
# necessarily keeps its own TypeScript copy (a different language cannot
# import this module) — see the module docstring and
# tests/invariants/test_database_resolver_parity.py, which pins the two to
# agree.
_HH_MM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

COMPOSE_POSTGRES_DEFAULTS: dict[str, str] = {
    "user": "support_agent",
    "password": "support_agent_dev_only",
    "host": "localhost",
    "db": "support_agent",
}


def render_compose_database_url(port: int) -> str:
    """The compose Postgres DSN for a given published host port. The only
    place `COMPOSE_POSTGRES_DEFAULTS` is turned into a connection string —
    `Settings`'s fallback and the e2e-parity test both call this rather than
    building the f-string a second time."""
    d = COMPOSE_POSTGRES_DEFAULTS
    return f"postgresql://{d['user']}:{d['password']}@{d['host']}:{port}/{d['db']}"


class Environment(str, Enum):
    development = "development"
    test = "test"
    staging = "staging"
    production = "production"


class Settings(BaseSettings):
    # `hide_input_in_errors=True` (TASK-0015.6, DEC-04): without it,
    # pydantic appends `input_value={...the entire raw input dict...}` to
    # EVERY validation error this class raises. That dict carries
    # SESSION_SECRET and (since TASK-0015) KNOWLEDGE_EMBEDDING_API_KEY, so
    # any misconfiguration — a bad crawl budget, a bad queue name — printed
    # both secrets to stderr and into whatever captured the startup crash.
    # A pre-existing leak, found by
    # `tests/api/test_embedding_provider_selection.py`'s
    # "the key never reaches an exception message" assertion and fixed at
    # the class rather than per-field: `SecretStr` does NOT close it
    # (verified — pydantic echoes the pre-coercion input either way), and a
    # per-message discipline in each validator cannot, because the leak is
    # in the envelope pydantic wraps around them.
    model_config = SettingsConfigDict(env_file=str(ENV_FILE), extra="ignore", hide_input_in_errors=True)

    environment: Environment = Environment.development
    # Host port docker-compose.yml publishes postgres on. Only consulted by
    # the database_url fallback below when DATABASE_URL is unset at every
    # higher-precedence level.
    postgres_port: int = 5432
    # Unset by default; filled by _fill_database_url below from
    # COMPOSE_POSTGRES_DEFAULTS + postgres_port. An explicit constructor
    # argument or DATABASE_URL (env or .env) short-circuits the fallback —
    # see the module docstring's precedence order.
    database_url: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    cors_allowed_origins_raw: str = Field(
        default="http://localhost:3000,http://localhost:5173",
        validation_alias="CORS_ALLOWED_ORIGINS",
    )
    # repr=False (TASK-0015.6 review advisory 1): keeps the value out of
    # repr(Settings)/str(Settings), which pydantic otherwise renders field
    # by field in the clear. Nothing logs a Settings instance today — this
    # is here so that the day someone adds a debug
    # `logger.info(f"settings={settings}")`, the signing secret does not go
    # to stdout and onward to wherever logs ship. Distinct from
    # `hide_input_in_errors` above, which closes the OTHER leak (the
    # ValidationError envelope); a secret needs both, and neither implies
    # the other. Proven by
    # tests/api/test_embedding_provider_selection.py::test_no_secret_appears_in_the_settings_repr.
    session_secret: str | None = Field(default=None, repr=False)
    # No explicit alias needed: pydantic-settings already derives the env
    # var name DEFAULT_AGENT_MODEL_ID by uppercasing the field name, same
    # as session_secret/SESSION_SECRET. An explicit validation_alias here
    # would (as it briefly did) make the field unsettable by its own
    # keyword in tests, since extra="ignore" swallows the mismatch silently.
    default_agent_model_id: str | None = None
    # api/main.py's lifespan-managed asyncpg.Pool bounds (TASK-0004 follow-up).
    # 0/10 mirror the values that used to be literals at the create_pool(...)
    # call site — module docstring above explains the min_size=0 default.
    database_pool_min_size: int = 0
    database_pool_max_size: int = 10
    # Width of knowledge_chunks.embedding (TASK-0004). Kept from drifting against
    # migrations/versions/0007_knowledge_chunks_pgvector.py's literal vector(64) by
    # tests/api/test_embedding_dimensions_drift.py — see module docstring above.
    embedding_dimensions: int = 64
    # TASK-0004 c1 (phase2-contracts.md §2/§3) — see module docstring above
    # for why this is defaulted rather than left unset like session_secret.
    knowledge_embedding_provider: str | None = "deterministic"
    knowledge_chunk_window_chars: int = 800
    knowledge_chunk_overlap_chars: int = 100
    knowledge_max_content_chars: int = 200_000
    knowledge_preview_max_limit: int = 20
    # TASK-0013 (phase2-contracts.md §17.1) — see module docstring above.
    knowledge_preview_text_max_chars: int = 2000
    knowledge_ingestion_failure_injection: bool = False
    # TASK-0010 (phase2-contracts.md §11.3) — see module docstring above.
    knowledge_job_lease_seconds: int = 60
    knowledge_job_heartbeat_seconds: int = 10
    knowledge_job_max_attempts: int = 3
    knowledge_worker_poll_seconds: float = 1.0
    # TASK-0010 group (b2) (in-task revision of migration 0008, §11.1/§11.3)
    # — see module docstring above.
    knowledge_job_queue: str = "default"
    # TASK-0010 group (c) (§11.3/§11.4) — see module docstring above.
    knowledge_job_execution: str = "inline"
    knowledge_sync_due_at: str = "02:00"
    # TASK-0011 (phase2-contracts.md §12.2/§12.8) — see module docstring above.
    knowledge_blob_root: str = "./var/blobs"
    knowledge_upload_max_bytes: int = 26_214_400
    knowledge_storage_quota_bytes: int = 1_073_741_824
    knowledge_filename_max_chars: int = 200
    knowledge_blob_reconcile_queue: str = "blob_reconcile"
    knowledge_blob_reconcile_interval_seconds: int = 300
    knowledge_blob_orphan_age_seconds: int = 3600
    # TASK-0012 (phase2-contracts.md §13.7) — see module docstring above.
    knowledge_parse_max_decompressed_bytes: int = 209_715_200
    knowledge_parse_max_pages: int = 500
    knowledge_parse_max_chars: int = 200_000
    knowledge_parse_timeout_s: int = 30
    knowledge_parse_memory_mb: int = 512
    knowledge_malware_scanner: str = "none"
    knowledge_malware_unavailable_policy: str = "refuse"
    # TASK-0012 (§13.3 memory enforcement policy, in-task revision
    # 2026-08-29) — see module docstring above.
    knowledge_parse_memory_enforcement: str = "rlimit"
    knowledge_clamd_host: str = "clamd"
    knowledge_clamd_port: int = 3310
    knowledge_clamd_timeout_s: int = 30
    # TASK-0014 (phase2-contracts.md §14.10) — see module docstring above.
    knowledge_crawl_user_agent: str = "EnterpriseSupportAgent-Crawler/1.0"
    knowledge_crawl_contact: str = ""
    knowledge_crawl_max_redirects: int = 5
    knowledge_crawl_max_body_bytes: int = 10_485_760
    knowledge_crawl_connect_timeout_s: int = 10
    knowledge_crawl_read_timeout_s: int = 20
    knowledge_crawl_sitemap_max_depth: int = 2
    # TASK-0015 (phase2-contracts.md §15.10) — see module docstring above.
    # The embedding triple has NO defaults by design (DEC-04): there is no
    # safe literal for a base URL, a model id or a key, and
    # _validate_embedding_provider below refuses an incomplete triple at
    # construction rather than at the first embed.
    knowledge_embedding_base_url: str | None = None
    knowledge_embedding_model: str | None = None
    # repr=False for the same reason as session_secret above (DEC-04:
    # "never logged, never echoed").
    knowledge_embedding_api_key: str | None = Field(default=None, repr=False)
    knowledge_embedding_timeout_s: float = 30.0
    knowledge_embedding_batch_size: int = 32
    # TASK-0015 (phase2-contracts.md §15.10) — the URL-sync crawl budget.
    # Declared here by subtask .6 (one owner per task for this file,
    # EXP-0004) and read by the crawl driver; neither declares its own.
    knowledge_crawl_concurrency: int = 4
    knowledge_crawl_per_host: int = 1
    knowledge_crawl_page_attempts: int = 3
    knowledge_crawl_wall_clock_s: int = 1800
    knowledge_crawl_max_pages: int = 200

    @model_validator(mode="after")
    def _fill_database_url(self) -> "Settings":
        """Precedence level 4: only reached when DATABASE_URL was unset at
        every level pydantic-settings already resolved for us (constructor
        kwarg, process env, repo-root .env) — those all set database_url
        directly, and pydantic-settings's own source ordering (init > env >
        dotenv > default) means this validator only ever sees None when none
        of them provided a value."""
        if not self.database_url:
            self.database_url = render_compose_database_url(self.postgres_port)
        return self

    @model_validator(mode="after")
    def _validate_pool_size(self) -> "Settings":
        """Fail closed at construction, like every other misconfiguration
        this module refuses rather than silently degrading (module
        docstring): a non-positive max_size, a negative min_size, or
        min_size exceeding max_size has no safe pool to build, so
        Settings() itself must raise rather than let api/main.py's
        lifespan hand asyncpg a value it will reject anyway with a less
        legible error."""
        if self.database_pool_max_size <= 0:
            raise ValueError(f"database_pool_max_size must be positive, got {self.database_pool_max_size!r}")
        if self.database_pool_min_size < 0:
            raise ValueError(f"database_pool_min_size must not be negative, got {self.database_pool_min_size!r}")
        if self.database_pool_min_size > self.database_pool_max_size:
            raise ValueError(
                f"database_pool_min_size ({self.database_pool_min_size!r}) must not exceed "
                f"database_pool_max_size ({self.database_pool_max_size!r})"
            )
        return self

    @model_validator(mode="after")
    def _validate_knowledge_chunking(self) -> "Settings":
        """Fail closed at construction, same discipline as
        `_validate_pool_size` (module docstring): a non-positive window,
        a negative overlap, or an overlap that is not strictly smaller
        than the window has no safe chunking behaviour to fall back to
        (chunking_fixed_window.py's step would be non-positive and could
        loop forever)."""
        if self.knowledge_chunk_window_chars <= 0:
            raise ValueError(
                f"knowledge_chunk_window_chars must be positive, got {self.knowledge_chunk_window_chars!r}"
            )
        if self.knowledge_chunk_overlap_chars < 0:
            raise ValueError(
                f"knowledge_chunk_overlap_chars must not be negative, got {self.knowledge_chunk_overlap_chars!r}"
            )
        if self.knowledge_chunk_overlap_chars >= self.knowledge_chunk_window_chars:
            raise ValueError(
                f"knowledge_chunk_overlap_chars ({self.knowledge_chunk_overlap_chars!r}) must be "
                f"smaller than knowledge_chunk_window_chars ({self.knowledge_chunk_window_chars!r})"
            )
        if self.knowledge_max_content_chars <= 0:
            raise ValueError(
                f"knowledge_max_content_chars must be positive, got {self.knowledge_max_content_chars!r}"
            )
        if self.knowledge_preview_max_limit <= 0:
            raise ValueError(
                f"knowledge_preview_max_limit must be positive, got {self.knowledge_preview_max_limit!r}"
            )
        if self.knowledge_preview_text_max_chars <= 0:
            raise ValueError(
                "knowledge_preview_text_max_chars must be positive, got "
                f"{self.knowledge_preview_text_max_chars!r}"
            )
        if self.knowledge_preview_text_max_chars > self.knowledge_max_content_chars:
            raise ValueError(
                f"knowledge_preview_text_max_chars ({self.knowledge_preview_text_max_chars!r}) must be <= "
                f"knowledge_max_content_chars ({self.knowledge_max_content_chars!r})"
            )
        if self.knowledge_ingestion_failure_injection and self.environment not in (
            Environment.development,
            Environment.test,
        ):
            raise ValueError(
                "knowledge_ingestion_failure_injection=true is refused outside "
                f"ENVIRONMENT=development|test (got {self.environment!r}) — this is a "
                "dev/test-only failure-injection seam, never a production behaviour."
            )
        return self

    @model_validator(mode="after")
    def _validate_knowledge_job_execution(self) -> "Settings":
        """Fail closed at construction (TASK-0010, phase2-contracts.md
        §11.3), same discipline as `_validate_knowledge_chunking`: a
        non-positive lease/heartbeat/max_attempts/poll interval has no
        safe worker behaviour to fall back to, and a lease no longer than
        the heartbeat interval could expire between two heartbeats even
        while the worker is healthy and renewing on schedule."""
        if self.knowledge_job_lease_seconds <= 0:
            raise ValueError(
                f"knowledge_job_lease_seconds must be positive, got {self.knowledge_job_lease_seconds!r}"
            )
        if self.knowledge_job_heartbeat_seconds <= 0:
            raise ValueError(
                f"knowledge_job_heartbeat_seconds must be positive, got {self.knowledge_job_heartbeat_seconds!r}"
            )
        if self.knowledge_job_lease_seconds <= self.knowledge_job_heartbeat_seconds:
            raise ValueError(
                f"knowledge_job_lease_seconds ({self.knowledge_job_lease_seconds!r}) must exceed "
                f"knowledge_job_heartbeat_seconds ({self.knowledge_job_heartbeat_seconds!r})"
            )
        if self.knowledge_job_max_attempts <= 0:
            raise ValueError(
                f"knowledge_job_max_attempts must be positive, got {self.knowledge_job_max_attempts!r}"
            )
        if self.knowledge_worker_poll_seconds <= 0:
            raise ValueError(
                f"knowledge_worker_poll_seconds must be positive, got {self.knowledge_worker_poll_seconds!r}"
            )
        if not self.knowledge_job_queue:
            raise ValueError(
                f"knowledge_job_queue must be non-empty, got {self.knowledge_job_queue!r}"
            )
        if self.knowledge_job_execution not in ("inline", "worker"):
            raise ValueError(
                f"knowledge_job_execution must be 'inline' or 'worker', got {self.knowledge_job_execution!r}"
            )
        if self.knowledge_job_execution == "inline" and self.environment not in (
            Environment.development,
            Environment.test,
        ):
            raise ValueError(
                "knowledge_job_execution='inline' is refused outside ENVIRONMENT=development|test "
                f"(got {self.environment!r}) — a production process must never silently host the "
                "ingestion pipeline in-request; set KNOWLEDGE_JOB_EXECUTION=worker instead."
            )
        if not _HH_MM_RE.match(self.knowledge_sync_due_at):
            raise ValueError(
                f"knowledge_sync_due_at must be 'HH:MM' in UTC (00-23:00-59), got {self.knowledge_sync_due_at!r}"
            )
        return self

    @model_validator(mode="after")
    def _validate_knowledge_storage(self) -> "Settings":
        """Fail closed at construction (TASK-0011, phase2-contracts.md
        §12.8), same discipline as `_validate_knowledge_job_execution`:
        a non-positive limit/interval has no safe upload/reconciler
        behaviour to fall back to, a quota smaller than the largest
        single upload could never be satisfied, and an orphan age no
        longer than the job lease could let the reconciler release an
        in-flight upload's reservation out from under a still-live
        worker lease. (§12.4's queue partition — a train worker never
        claiming a reconcile row — is enforced by workers claiming from
        KNOWLEDGE_JOB_QUEUE only, not by any relationship between
        KNOWLEDGE_JOB_QUEUE and KNOWLEDGE_BLOB_RECONCILE_QUEUE; an
        earlier equality refusal here was withdrawn 2026-08-28, see
        KNOWLEDGE_BLOB_RECONCILE_QUEUE's own docstring entry above.)"""
        if self.knowledge_upload_max_bytes <= 0:
            raise ValueError(
                f"knowledge_upload_max_bytes must be positive, got {self.knowledge_upload_max_bytes!r}"
            )
        if self.knowledge_storage_quota_bytes <= 0:
            raise ValueError(
                f"knowledge_storage_quota_bytes must be positive, got {self.knowledge_storage_quota_bytes!r}"
            )
        if self.knowledge_storage_quota_bytes < self.knowledge_upload_max_bytes:
            raise ValueError(
                f"knowledge_storage_quota_bytes ({self.knowledge_storage_quota_bytes!r}) must be >= "
                f"knowledge_upload_max_bytes ({self.knowledge_upload_max_bytes!r})"
            )
        if self.knowledge_filename_max_chars <= 0:
            raise ValueError(
                f"knowledge_filename_max_chars must be positive, got {self.knowledge_filename_max_chars!r}"
            )
        if not self.knowledge_blob_reconcile_queue:
            raise ValueError(
                f"knowledge_blob_reconcile_queue must be non-empty, got {self.knowledge_blob_reconcile_queue!r}"
            )
        # §12.8 in-task revision (2026-08-28): the original "!=
        # knowledge_job_queue" rule here was a design error, withdrawn by
        # the team lead — KNOWLEDGE_BLOB_RECONCILE_QUEUE is read by
        # ENQUEUERS only (app, scheduler, CLI); a worker process claims
        # from KNOWLEDGE_JOB_QUEUE, never from this field. The compose
        # `reconciler` service is a plain worker whose KNOWLEDGE_JOB_QUEUE
        # happens to equal the reconcile queue value — the two
        # legitimately coincide in that one process, so refusing equality
        # here made the reconciler itself unsatisfiable. See
        # docstring above (KNOWLEDGE_BLOB_RECONCILE_QUEUE) for the current
        # text.
        if self.knowledge_blob_reconcile_interval_seconds <= 0:
            raise ValueError(
                "knowledge_blob_reconcile_interval_seconds must be positive, got "
                f"{self.knowledge_blob_reconcile_interval_seconds!r}"
            )
        if self.knowledge_blob_orphan_age_seconds <= self.knowledge_job_lease_seconds:
            raise ValueError(
                f"knowledge_blob_orphan_age_seconds ({self.knowledge_blob_orphan_age_seconds!r}) must "
                f"exceed knowledge_job_lease_seconds ({self.knowledge_job_lease_seconds!r})"
            )
        return self

    @model_validator(mode="after")
    def _validate_file_processing_and_scanner(self) -> "Settings":
        """Fail closed at construction (TASK-0012, phase2-contracts.md
        §13.7), same discipline as `_validate_knowledge_storage`: every
        parse ceiling and the scanner selection has no safe fallback
        behaviour, so a bad value refuses here rather than surfacing as a
        confusing failure deep inside `parser_sandbox.py` or the clamd
        adapter."""
        if self.knowledge_parse_max_decompressed_bytes <= 0:
            raise ValueError(
                "knowledge_parse_max_decompressed_bytes must be positive, got "
                f"{self.knowledge_parse_max_decompressed_bytes!r}"
            )
        if self.knowledge_parse_max_pages <= 0:
            raise ValueError(
                f"knowledge_parse_max_pages must be positive, got {self.knowledge_parse_max_pages!r}"
            )
        if self.knowledge_parse_max_chars <= 0:
            raise ValueError(
                f"knowledge_parse_max_chars must be positive, got {self.knowledge_parse_max_chars!r}"
            )
        if self.knowledge_parse_max_chars > self.knowledge_max_content_chars:
            raise ValueError(
                f"knowledge_parse_max_chars ({self.knowledge_parse_max_chars!r}) must be <= "
                f"knowledge_max_content_chars ({self.knowledge_max_content_chars!r})"
            )
        if self.knowledge_parse_timeout_s <= 0:
            raise ValueError(
                f"knowledge_parse_timeout_s must be positive, got {self.knowledge_parse_timeout_s!r}"
            )
        if self.knowledge_parse_timeout_s >= self.knowledge_job_lease_seconds:
            raise ValueError(
                f"knowledge_parse_timeout_s ({self.knowledge_parse_timeout_s!r}) must be strictly "
                f"less than knowledge_job_lease_seconds ({self.knowledge_job_lease_seconds!r})"
            )
        if self.knowledge_parse_memory_mb <= 0:
            raise ValueError(
                f"knowledge_parse_memory_mb must be positive, got {self.knowledge_parse_memory_mb!r}"
            )
        if self.knowledge_malware_scanner not in ("none", "clamd"):
            raise ValueError(
                f"knowledge_malware_scanner must be 'none' or 'clamd', got {self.knowledge_malware_scanner!r}"
            )
        if self.knowledge_malware_unavailable_policy not in ("refuse", "skip"):
            raise ValueError(
                "knowledge_malware_unavailable_policy must be 'refuse' or 'skip', got "
                f"{self.knowledge_malware_unavailable_policy!r}"
            )
        if (
            self.knowledge_malware_scanner == "none"
            and self.environment not in (Environment.development, Environment.test)
            and self.knowledge_malware_unavailable_policy != "skip"
        ):
            raise ValueError(
                "knowledge_malware_scanner='none' is refused outside ENVIRONMENT=development|test "
                f"(got {self.environment!r}) unless knowledge_malware_unavailable_policy='skip' is "
                "explicit — a production process must never silently skip malware scanning."
            )
        if not self.knowledge_clamd_host:
            raise ValueError(f"knowledge_clamd_host must be non-empty, got {self.knowledge_clamd_host!r}")
        if self.knowledge_clamd_port <= 0:
            raise ValueError(f"knowledge_clamd_port must be positive, got {self.knowledge_clamd_port!r}")
        if self.knowledge_clamd_timeout_s <= 0:
            raise ValueError(
                f"knowledge_clamd_timeout_s must be positive, got {self.knowledge_clamd_timeout_s!r}"
            )
        if self.knowledge_parse_memory_enforcement not in ("rlimit", "none"):
            raise ValueError(
                "knowledge_parse_memory_enforcement must be 'rlimit' or 'none', got "
                f"{self.knowledge_parse_memory_enforcement!r}"
            )
        if self.knowledge_parse_memory_enforcement == "none" and self.environment not in (
            Environment.development,
            Environment.test,
        ):
            raise ValueError(
                "knowledge_parse_memory_enforcement='none' is refused outside "
                f"ENVIRONMENT=development|test (got {self.environment!r}) — unlike "
                "knowledge_malware_scanner, there is no skip-policy override here: a production "
                "process must always enforce a memory ceiling on the parser child."
            )
        return self

    @model_validator(mode="after")
    def _validate_crawl_fetch(self) -> "Settings":
        """Fail closed at construction (TASK-0014, phase2-contracts.md
        §14.10), same discipline as `_validate_file_processing_and_scanner`:
        "a value outside its stated range is refused, never clamped to the
        nearest legal one — a clamped KNOWLEDGE_CRAWL_MAX_REDIRECTS=50
        would silently run a 5-hop policy while its operator believed
        otherwise".

        `knowledge_crawl_contact` is deliberately NOT checked here. §14.10
        states it "fails Settings construction", but this repo's `.env`
        does not set it and every `Settings()` call site in the suite
        would raise — the same situation `test_knowledge_config_fields.py`
        records for `knowledge_embedding_provider`. It is enforced instead
        at `adapters/knowledge/safe_http_fetcher.py`'s `crawl_user_agent`,
        which every fetcher construction routes through, so an
        unattributed crawler still cannot reach the network. See
        `tests/api/test_url_fetch_settings.py`'s docstring."""
        if not self.knowledge_crawl_user_agent.strip():
            raise ValueError(
                "knowledge_crawl_user_agent must be non-empty, got "
                f"{self.knowledge_crawl_user_agent!r}"
            )
        if not 1 <= self.knowledge_crawl_max_redirects <= 5:
            raise ValueError(
                "knowledge_crawl_max_redirects must be between 1 and 5, got "
                f"{self.knowledge_crawl_max_redirects!r}"
            )
        if self.knowledge_crawl_max_body_bytes <= 0:
            raise ValueError(
                "knowledge_crawl_max_body_bytes must be positive, got "
                f"{self.knowledge_crawl_max_body_bytes!r}"
            )
        if self.knowledge_crawl_connect_timeout_s <= 0:
            raise ValueError(
                "knowledge_crawl_connect_timeout_s must be positive, got "
                f"{self.knowledge_crawl_connect_timeout_s!r}"
            )
        if self.knowledge_crawl_read_timeout_s <= 0:
            raise ValueError(
                "knowledge_crawl_read_timeout_s must be positive, got "
                f"{self.knowledge_crawl_read_timeout_s!r}"
            )
        if not 1 <= self.knowledge_crawl_sitemap_max_depth <= 2:
            raise ValueError(
                "knowledge_crawl_sitemap_max_depth must be 1 or 2, got "
                f"{self.knowledge_crawl_sitemap_max_depth!r}"
            )
        return self

    @model_validator(mode="after")
    def _validate_url_sync_and_embedding_provider(self) -> "Settings":
        """Fail closed at construction (TASK-0015, phase2-contracts.md
        §15.10/§15.11, DEC-04), same discipline as
        `_validate_file_processing_and_scanner` and `_validate_crawl_fetch`:
        **a value outside its stated range is refused, never clamped to
        the nearest legal one.** There is no safe fallback because a
        clamped budget is a budget nobody can read: a clamped
        KNOWLEDGE_CRAWL_CONCURRENCY=500 would run a 16-way crawl while
        its operator believed a 500-way one was configured, and the
        difference only ever surfaces as somebody else's rate limit.

        DEC-04's two refusals:

        1. `openai_compatible` with any of base URL / model / API key
           unset is refused, naming WHICH of the three is missing and
           never echoing the key. Discovering an unconfigured embedding
           backend at the first embed means the document was already
           accepted and the job already leased.

        2. `deterministic` (or unset) outside development|test is
           refused. This is the decision DEC-04 was open to make: a
           production deployment that silently embeds with a hash
           function returns plausible-looking nonsense, retrieval
           degrades to noise, and nothing anywhere fails.

        Note the asymmetry with `knowledge_crawl_contact` and with
        `knowledge_embedding_provider`'s own history — this file's
        docstring and `tests/api/test_knowledge_config_fields.py` record
        that some fields cannot be made mandatory, because every
        `Settings()` call site in the suite would raise. The ENVIRONMENT
        gate is exactly what makes this one safe: the suite runs as
        `test` and development runs as `development`, so both are
        unaffected, while staging and production are not. Existing
        production-environment `Settings(...)` constructions in the suite
        license themselves explicitly by naming a provider, the same way
        TASK-0012's `knowledge_malware_scanner="clamd"` gate required."""
        if self.knowledge_embedding_timeout_s <= 0:
            raise ValueError(
                "knowledge_embedding_timeout_s must be positive, got "
                f"{self.knowledge_embedding_timeout_s!r}"
            )
        if not 1 <= self.knowledge_embedding_batch_size <= 256:
            raise ValueError(
                "knowledge_embedding_batch_size must be between 1 and 256, got "
                f"{self.knowledge_embedding_batch_size!r}"
            )
        if not 1 <= self.knowledge_crawl_concurrency <= 16:
            raise ValueError(
                "knowledge_crawl_concurrency must be between 1 and 16, got "
                f"{self.knowledge_crawl_concurrency!r}"
            )
        if not 1 <= self.knowledge_crawl_per_host <= 4:
            raise ValueError(
                f"knowledge_crawl_per_host must be between 1 and 4, got {self.knowledge_crawl_per_host!r}"
            )
        if self.knowledge_crawl_per_host > self.knowledge_crawl_concurrency:
            raise ValueError(
                f"knowledge_crawl_per_host ({self.knowledge_crawl_per_host!r}) must be <= "
                f"knowledge_crawl_concurrency ({self.knowledge_crawl_concurrency!r})"
            )
        if not 1 <= self.knowledge_crawl_page_attempts <= 5:
            raise ValueError(
                "knowledge_crawl_page_attempts must be between 1 and 5, got "
                f"{self.knowledge_crawl_page_attempts!r}"
            )
        if self.knowledge_crawl_wall_clock_s <= 0:
            raise ValueError(
                "knowledge_crawl_wall_clock_s must be positive, got "
                f"{self.knowledge_crawl_wall_clock_s!r}"
            )
        if not 1 <= self.knowledge_crawl_max_pages <= 2000:
            raise ValueError(
                f"knowledge_crawl_max_pages must be between 1 and 2000, got {self.knowledge_crawl_max_pages!r}"
            )
        if self.knowledge_embedding_provider == "openai_compatible":
            # Names the missing variables, never their values — the key's
            # value must not reach an exception message (DEC-04).
            missing = [
                name
                for name, value in (
                    ("KNOWLEDGE_EMBEDDING_BASE_URL", self.knowledge_embedding_base_url),
                    ("KNOWLEDGE_EMBEDDING_MODEL", self.knowledge_embedding_model),
                    ("KNOWLEDGE_EMBEDDING_API_KEY", self.knowledge_embedding_api_key),
                )
                if value is None or not value.strip()
            ]
            if missing:
                raise ValueError(
                    "KNOWLEDGE_EMBEDDING_PROVIDER='openai_compatible' requires "
                    f"{', '.join(missing)} to be set (phase2-contracts.md §15.11, DEC-04) — "
                    "refused at Settings construction rather than at the first embed, so a "
                    "misconfigured deployment never accepts a document it cannot embed."
                )
        elif self.knowledge_embedding_provider in (None, "deterministic") and self.environment not in (
            Environment.development,
            Environment.test,
        ):
            raise ValueError(
                f"KNOWLEDGE_EMBEDDING_PROVIDER={self.knowledge_embedding_provider!r} is refused "
                f"outside ENVIRONMENT=development|test (got {self.environment!r}) — a production "
                "deployment must not embed with the deterministic development provider "
                "(phase2-contracts.md §15.11, DEC-04): it returns plausible-looking nonsense and "
                "nothing downstream catches it. Set KNOWLEDGE_EMBEDDING_PROVIDER=openai_compatible "
                "with its base URL, model and API key."
            )
        return self

    @property
    def cors_allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins_raw.split(",") if origin.strip()]

    @property
    def database_fingerprint(self) -> str:
        """`host:port/dbname` plus the first 8 hex characters of
        sha256(database_url) — enough to tell two endpoints apart in
        evidence/logs without ever writing a password (or the rest of the
        DSN) into a committed ledger record."""
        # database_url is Optional only so pydantic-settings can leave it
        # unset for _fill_database_url to fill (levels 2-4 of the precedence
        # order); by the time any Settings instance is constructed, that
        # validator has already run and guaranteed a str. Asserted, not
        # silently narrowed, so a future refactor that skips the validator
        # fails loudly here instead of producing a fingerprint of "None".
        database_url = self.database_url
        assert database_url is not None, "database_url unset after _fill_database_url ran"
        parts = urlsplit(database_url)
        location = f"{parts.hostname}:{parts.port}{parts.path}"
        digest = hashlib.sha256(database_url.encode("utf-8")).hexdigest()[:8]
        return f"{location}#{digest}"


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings singleton. Tests construct `Settings(...)`
    directly instead of mutating the environment and calling this."""
    return Settings()


def get_request_settings(request: Request) -> Settings:
    """The `Settings` instance `create_app` was actually built with
    (`app.state.settings`), rather than the process-wide `get_settings()`
    singleton. Request handlers that need to agree with `create_app`'s
    identity-provider/session-secret choices (e.g. a test passing a
    `Settings(...)` explicitly) must depend on this, not `get_settings`,
    or they'll silently read a different (real-env) `Settings` instance."""
    return request.app.state.settings  # type: ignore[no-any-return]
