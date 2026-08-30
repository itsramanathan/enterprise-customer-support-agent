"""Knowledge slice 1 HTTP surface (TASK-0004 c2, `docs/specs/
phase2-contracts.md` §4/§5/§6/§6.1) — source CRUD, train, jobs, and
retrieval preview under `/api/v1/workspaces/{ws}/agents/{aid}/knowledge`.

Reuses `routes/v1.py`'s house style throughout: `require_membership` gates
every route, `_require_agent` gives the identical 404 an unknown agent
would produce, and pagination on `GET .../sources` shares `v1.py`'s
`MAX_PAGE_SIZE`/`require_limit_when_offset_given` rather than
re-implementing the "offset requires limit" guard a second time (spec
§6.1: "adopts the agents-list amendment verbatim").

Every mutating handler here does the same shape v1.py's docstring
describes for agents: (1) validate the request against the loaded
source's state before touching the repository (source_type/disabled
checks), (2) call exactly one repository method per logical mutation —
each already writes its own audit event in the same transaction (c1) —
and (3) return the fresh `KnowledgeSourceRow`/`IngestionJobRow`,
serialized. `POST .../train` is the one exception: it also runs
`InlineIngestionRunner.run()` inline, synchronously, before returning —
the runner IS the request in this slice (phase2-contracts.md §2, "executes
synchronously inside the request").
"""
from __future__ import annotations

import hashlib
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, model_validator

from enterprise_support_agent.adapters.knowledge.chunking_fixed_window import (
    FixedWindowChunkingStrategy,
)
from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind, translate
from enterprise_support_agent.adapters.knowledge.filenames import (
    content_disposition_attachment,
    normalise_filename,
)
from enterprise_support_agent.adapters.knowledge.ingestion_runner import InlineIngestionRunner
from enterprise_support_agent.adapters.knowledge.malware_scanner_none import malware_scanner_for
from enterprise_support_agent.api.config import Environment, Settings, get_request_settings
from enterprise_support_agent.api.errors import (
    BlobNotAvailableHttpError,
    ConflictError,
    LengthRequiredError,
    MultipartInvalidHttpError,
    NotFoundError,
    StorageQuotaExceededHttpError,
    UploadTooLargeError,
)
from enterprise_support_agent.api.multipart_stream import (
    MultipartInvalidError,
    ParsedFilePart,
    stream_multipart_file,
)
from enterprise_support_agent.api.repository import (
    SOURCE_Q_MAX_CHARS,
    SOURCE_STATUS_FILTERS,
    SOURCE_TYPES,
    BlobNotAvailableError,
    BlobRow,
    FileSourceSummary,
    IngestionJobConflictError,
    IngestionJobRow,
    KnowledgeSourceRow,
    SourceAlreadyDisabledError,
    SourceDisabledError,
    SourceNotFoundError,
    SourceSyncStateRow,
    SourceVersionRow,
    StorageQuotaExceededError,
    WorkspaceAgentRepository,
)
from enterprise_support_agent.api.request_context import get_request_id
from enterprise_support_agent.api.routes.v1 import (
    MAX_PAGE_SIZE,
    _reject_blank,
    _require_agent,
    require_limit_when_offset_given,
)
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy as get_repository
from enterprise_support_agent.api.tenancy import require_membership
from enterprise_support_agent.domain.knowledge import ChunkingOptions, derive_source_status
from enterprise_support_agent.knowledge.crawl_config import (
    CrawlConfigError,
    parse_crawl_config,
    to_json,
)
from enterprise_support_agent.ports.blob_store import BlobStore, temp_key_for

# §1: "1..500 pairs, each field 1..4000 chars" — contract literals, not
# `Settings`-configured (unlike `KNOWLEDGE_MAX_CONTENT_CHARS`, which IS a
# `Settings` field because it gates a text source's freeform content, a
# genuinely deployment-tunable limit; the qa bounds are part of the
# frozen wire contract itself).
_QA_MAX_PAIRS = 500
_QA_FIELD_MAX_CHARS = 4000

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge")

# TASK-0011 (§12.3): the cap on any NON-FILE multipart field (only
# `title`, POST-only, exists today) — a pure IO-shape constant, same
# discipline `blob_store_local.py`'s `READ_CHUNK_BYTES` documents for
# itself, not a product limit `Settings` needs to expose: nothing in this
# codebase's UI ever sends a `title` anywhere near this size, and a field
# this large is a malformed/hostile request regardless of what any future
# UI might want, so it is never deployment-tunable.
_MAX_UPLOAD_FIELD_BYTES = 4096


def get_blob_store(request: Request) -> BlobStore:
    """TASK-0011 (§12.2/§12.8): same shape as `api/tenancy.py`'s
    `get_repository_for_tenancy` — reads `request.app.state.blob_store`
    (constructed in `api/main.py`'s lifespan) rather than a process-wide
    singleton, so offline tests can override this dependency with their
    own `LocalBlobStore` under `tmp_path` exactly like they already
    override `get_repository_for_tenancy`."""
    return request.app.state.blob_store


def _validation_error(loc: tuple[str, ...], msg: str) -> RequestValidationError:
    """Same shape as `v1.py`'s `require_limit_when_offset_given` — a
    manual 422 for checks pydantic can't express because they depend on
    `Settings` (oversized content) or on the loaded source's DB state
    (content/qa vs. the source's actual `source_type`), not just the
    request body in isolation."""
    return RequestValidationError([{"loc": loc, "msg": msg, "type": "value_error"}])


def _parsed_crawl_config(raw: dict[str, Any], settings: Settings) -> dict[str, object]:
    """§16.1: validate fail-closed, then hand back the CANONICAL jsonb the
    repository stores. `max_pages`'s ceiling is passed in from `Settings`
    — `knowledge/crawl_config.py` imports no config of its own, which
    keeps TASK-0015's ownership of `KNOWLEDGE_CRAWL_MAX_PAGES` intact and
    the module unit-testable with no environment (TASK-0016 declares no
    setting).

    A `CrawlConfigError`'s `loc` is relative to the config object, so it
    is prefixed here and the caller reads
    `("body","crawl_config","seed_urls",3)` — the index is what stops an
    operator who pasted twenty URLs from having to guess which one
    failed."""
    try:
        parsed = parse_crawl_config(raw, max_pages_cap=settings.knowledge_crawl_max_pages)
    except CrawlConfigError as exc:
        raise _validation_error(("body", "crawl_config", *exc.loc), str(exc)) from exc  # type: ignore[arg-type]
    return to_json(parsed)


def _reject_blank_or_oversized_qa_field(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    if len(stripped) > _QA_FIELD_MAX_CHARS:
        raise ValueError(f"must not exceed {_QA_FIELD_MAX_CHARS} characters")
    return stripped


class QAPairBody(BaseModel):
    question: str
    answer: str

    @model_validator(mode="after")
    def _validate_fields(self) -> "QAPairBody":
        object.__setattr__(self, "question", _reject_blank_or_oversized_qa_field(self.question))
        object.__setattr__(self, "answer", _reject_blank_or_oversized_qa_field(self.answer))
        return self


def _qa_to_content(qa: list[QAPairBody]) -> str:
    """A qa source still needs a `content` string for `create_source`'s
    repository signature (c1) — this is what the ingestion pipeline
    chunks/embeds; the structured `qa` field is what the UI/API echo back
    unmangled. Deterministic, human-readable, not part of any frozen
    wire shape."""
    return "\n\n".join(f"Q: {pair.question}\nA: {pair.answer}" for pair in qa)


def _qa_to_repo_shape(qa: list[QAPairBody] | None) -> list[dict[str, str]] | None:
    if qa is None:
        return None
    return [{"question": pair.question, "answer": pair.answer} for pair in qa]


class CreateSourceBody(BaseModel):
    source_type: str
    title: str
    content: str | None = None
    qa: list[QAPairBody] | None = None
    # TASK-0016 (§16.1). Typed as a raw object, NOT a pydantic submodel:
    # a submodel silently drops keys it does not declare, and
    # `respect_robots` must be REFUSED rather than ignored. Every rule
    # lives in `knowledge/crawl_config.py::parse_crawl_config`, which also
    # owns the `loc` tuples an operator needs to find the offending entry.
    crawl_config: dict[str, Any] | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> "CreateSourceBody":
        if self.source_type not in ("text", "qa", "url"):
            raise ValueError("source_type must be one of 'text', 'qa', 'url'")
        object.__setattr__(self, "title", _reject_blank(self.title))
        if self.source_type == "url":
            # The route-level half of migration 0011's pairing CHECK, so
            # the caller reads a typed 422 instead of a constraint
            # violation surfacing as a 500 — the constraint is the
            # backstop, not the error message (§16.1).
            if self.crawl_config is None:
                raise ValueError("crawl_config is required for a url source")
            if self.qa is not None:
                raise ValueError("qa is not allowed for a url source")
            if self.content is not None:
                # A url source's content arrives from a SYNC, never from
                # the request body.
                raise ValueError("content is not allowed for a url source")
            return self
        if self.crawl_config is not None:
            raise ValueError(f"crawl_config is not allowed for a {self.source_type} source")
        if self.source_type == "text":
            if self.qa is not None:
                raise ValueError("qa is not allowed for a text source")
            if self.content is None or not self.content.strip():
                raise ValueError("content is required and must not be blank for a text source")
        else:
            if self.content is not None:
                raise ValueError("content is not allowed for a qa source")
            if not self.qa:
                raise ValueError("qa is required for a qa source (1..500 pairs)")
            if len(self.qa) > _QA_MAX_PAIRS:
                raise ValueError(f"qa must contain at most {_QA_MAX_PAIRS} pairs")
        return self


class UpdateSourceBody(BaseModel):
    title: str | None = None
    content: str | None = None
    qa: list[QAPairBody] | None = None
    # TASK-0016 (§16.2) — same raw-object reasoning as CreateSourceBody.
    crawl_config: dict[str, Any] | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> "UpdateSourceBody":
        if self.title is not None:
            object.__setattr__(self, "title", _reject_blank(self.title))
        if self.content is not None and not self.content.strip():
            raise ValueError("content must not be blank when present")
        if self.content is not None and self.qa is not None:
            raise ValueError("content and qa may not both be present in the same edit")
        if self.qa is not None and len(self.qa) > _QA_MAX_PAIRS:
            raise ValueError(f"qa must contain at most {_QA_MAX_PAIRS} pairs")
        if self.crawl_config is not None and (self.content is not None or self.qa is not None):
            raise ValueError("crawl_config may not be combined with a content or qa edit")
        return self


class DisableSourceBody(BaseModel):
    reason: str | None = None


class TrainSourceBody(BaseModel):
    reason: str | None = None
    # TASK-0004 group (f) — the e2e transport-failure-injection seam
    # (phase2-contracts.md §10). A PER-REQUEST opt-in rather than a
    # process-wide always-fail flag: `Settings.knowledge_ingestion_failure_injection`
    # is resolved once at app startup, so an e2e run that needs both a
    # normal train journey and a failure-injection journey against the SAME
    # live stack cannot flip it mid-suite. Honoured (see train_source below)
    # only when the flag is on AND the environment is development|test —
    # never in production, and never silently ignored: an opt-in sent
    # anywhere else is refused 422, not quietly downgraded to a normal train.
    inject_failure: bool = False


class RetrievalPreviewBody(BaseModel):
    query: str
    limit: int | None = None

    @model_validator(mode="after")
    def _validate_query(self) -> "RetrievalPreviewBody":
        object.__setattr__(self, "query", _reject_blank(self.query))
        return self


# --- serialization (spec §6 frozen shapes) --------------------------------


def _serialize_active_version(vs: Any) -> dict[str, object] | None:
    if vs is None:
        return None
    return {
        "id": str(vs.id),
        "version": vs.version,
        "content_sha256": vs.content_sha256,
        "created_at": vs.created_at.isoformat(),
    }


def _serialize_latest_version(vs: Any) -> dict[str, object] | None:
    if vs is None:
        return None
    return {
        "id": str(vs.id),
        "version": vs.version,
        "content_sha256": vs.content_sha256,
        "status": vs.status,
        "created_at": vs.created_at.isoformat(),
    }


def _serialize_job_summary(js: Any) -> dict[str, object] | None:
    if js is None:
        return None
    return {
        "id": str(js.id),
        "status": js.status,
        "error": js.error,
        "finished_at": js.finished_at.isoformat() if js.finished_at else None,
    }


def _serialize_file(f: FileSourceSummary | None) -> dict[str, object] | None:
    if f is None:
        return None
    return {
        "name": f.name,
        "mime_type": f.mime_type,
        "byte_size": f.byte_size,
        "scan_status": f.scan_status,
        "blob_state": f.blob_state,
        # TASK-0012 (§13.1): null until a scan (or rescan) has actually
        # run — see `FileSourceSummary`'s own docstring in api/repository.py.
        "scan_engine": f.scan_engine,
        "scan_signature_version": f.scan_signature_version,
        "scanned_at": f.scanned_at.isoformat() if f.scanned_at else None,
    }


def _serialize_sync_state(
    state: SourceSyncStateRow | None, row: KnowledgeSourceRow
) -> dict[str, object]:
    """§16.2's `sync_state`, from TASK-0015's EXISTING
    `get_source_sync_state`. No second read is written here — a twin would
    be a second authority for one fact and could drift from the one the
    sync engine writes.

    `last_synced_at` is DERIVED, not a column: `SourceSyncStateRow` has no
    such field and §16.2 says to take it from the active snapshot's own
    timestamp. A url source's active version IS its active snapshot, so
    that version's `created_at` is when the corpus the agent answers from
    was last assembled. `None` before the first sync.

    The two counts are passed through UNCHANGED. `page_count` is
    active-snapshot membership and `tombstoned_count` is
    `knowledge_pages.tombstoned_at IS NOT NULL`; they are independent
    numbers over different tables on purpose (§15.4) and "correcting"
    the second to be membership-derived is a regression that looks like a
    consistency fix."""
    active = row.active_version
    return {
        "last_synced_at": active.created_at.isoformat() if active is not None else None,
        "next_sync_at": state.next_sync_at.isoformat()
        if state is not None and state.next_sync_at is not None
        else None,
        "last_sync_error": state.last_sync_error if state is not None else None,
        "page_count": state.page_count if state is not None else 0,
        "tombstoned_count": state.tombstoned_count if state is not None else 0,
    }


async def _source_payload(
    repository: WorkspaceAgentRepository,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    row: KnowledgeSourceRow,
) -> dict[str, object]:
    """`_serialize_source` plus §16.2's `url` block, which needs a read.

    The sync-state read is per url source rather than batched: a batched
    twin read is exactly what §16.2 forbids, so a list page carrying N url
    sources issues N calls to the one existing method. Bounded by the
    page in the paginated path; the unpaginated path is an agent's whole
    corpus, which is the same shape every other read on this route
    already has."""
    url_block: dict[str, object] | None = None
    if row.source_type == "url":
        sync_state = await repository.get_source_sync_state(workspace_id, agent_id, row.id)
        url_block = {
            "crawl_config": row.crawl_config or {},
            "sync_state": _serialize_sync_state(sync_state, row),
        }
    return _serialize_source(row, url=url_block)


def _serialize_source(
    row: KnowledgeSourceRow, *, url: dict[str, object] | None = None
) -> dict[str, object]:
    # `JobSummary.status` is plain `str` at the repository layer (the DB
    # CHECK constraint enforces the enum, not mypy — same shape
    # `ingestion_runner.py`'s own `# type: ignore[arg-type]` documents for
    # `IngestionJobRow.status`); `derive_source_status` narrows it to a
    # `Literal`.
    latest_job_status = row.latest_job.status if row.latest_job else None
    status = derive_source_status(
        disabled_at=row.disabled_at,
        active_version_id=row.active_version_id,
        latest_job_status=latest_job_status,  # type: ignore[arg-type]
        has_version=row.latest_version is not None,
    )
    return {
        "id": str(row.id),
        "agent_id": str(row.agent_id),
        "source_type": row.source_type,
        "title": row.title,
        "status": status,
        "active_version": _serialize_active_version(row.active_version),
        "latest_version": _serialize_latest_version(row.latest_version),
        "latest_job": _serialize_job_summary(row.latest_job),
        "file": _serialize_file(row.file),
        # TASK-0016 (§16.2): `null` for text/qa/file — an absent key, or an
        # empty/default-filled crawl_config on a text source, would suggest
        # crawl settings that can never take effect. Same shape
        # `_serialize_file` already returns `None` in.
        "url": url,
        "disabled_at": row.disabled_at.isoformat() if row.disabled_at else None,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _serialize_version(v: SourceVersionRow, *, include_content: bool) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": str(v.id),
        "version": v.version,
        "content_sha256": v.content_sha256,
        "status": v.status,
        "created_at": v.created_at.isoformat(),
    }
    if include_content:
        payload["content"] = v.content
        payload["qa"] = v.qa
    return payload


def _serialize_job(job: IngestionJobRow) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": str(job.id),
        "source_id": str(job.source_id),
        "source_version_id": str(job.source_version_id),
        "status": job.status,
        "error": job.error,
        # TASK-0012 group (d) follow-up (group (g) finding): the closed-set
        # `failure_kind` (contracts §13.4's "the kind IS the closed-set
        # identity of a failure") was written to every failed job row but
        # never exposed here — a client could only infer it by matching
        # `error`'s static translated sentence. `None` on a
        # queued/running/succeeded job, same as `error`.
        "failure_kind": job.failure_kind,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat(),
    }
    # TASK-0016 (§15.8): the crawl worker records per-page failures on
    # `ingestion_jobs.progress`, but nothing here ever emitted them — the
    # rows existed in the database and no client could read them, so the
    # per-page failure UI had no data source. Found during TASK-0016.4's
    # orientation.
    #
    # Rendered VERBATIM: `error_kind` is a member of §15.8's closed
    # CRAWL_FAILURE_KINDS vocabulary, authored in the backend, and is
    # never a raw exception string and never a resolved IP address — a
    # failure record leaking the address a hostname resolved to would
    # hand back exactly the network information §14.2 exists to withhold.
    # So this reshapes nothing and authors no string of its own.
    #
    # ABSENT, not an empty object, when there is nothing to report — the
    # same discipline the retrieval preview's `page` key follows (§16.2).
    # An empty `progress` on a text/qa/file train job would invite a UI to
    # render "0 pages failed" for a source that was never crawled.
    if job.progress:
        payload["progress"] = job.progress
    return payload


# --- routes ----------------------------------------------------------------


@router.get("/sources")
async def list_sources(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    limit: Annotated[int | None, Query(gt=0, le=MAX_PAGE_SIZE)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
    q: str | None = None,
    source_type: str | None = None,
    status: str | None = None,
    membership=Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    # Order matters, same reasoning `preview_source_version` documents:
    # membership and `_require_agent` run BEFORE the filters are validated,
    # so a non-member or a caller naming another workspace's agent gets
    # I2's 404 rather than a 422 — otherwise a malformed filter would
    # answer differently from a well-formed one and become a
    # workspace-existence oracle.
    await _require_agent(repository, workspace_id, agent_id)

    # §16.3. Each of these is REFUSED rather than ignored: an ignored
    # filter returns a superset the caller believes is a subset, and a
    # truncated `q` returns results for a query nobody typed.
    if q is not None and len(q) > SOURCE_Q_MAX_CHARS:
        raise _validation_error(
            ("query", "q"), f"q must not exceed {SOURCE_Q_MAX_CHARS} characters"
        )
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise _validation_error(
            ("query", "source_type"), f"source_type must be one of: {', '.join(SOURCE_TYPES)}"
        )
    if status is not None and status not in SOURCE_STATUS_FILTERS:
        raise _validation_error(
            ("query", "status"), f"status must be one of: {', '.join(SOURCE_STATUS_FILTERS)}"
        )

    if limit is None and offset is None:
        sources = await repository.list_sources(
            workspace_id, agent_id, q=q, source_type=source_type, status=status
        )
        return {
            "sources": [
                await _source_payload(repository, workspace_id, agent_id, s) for s in sources
            ]
        }

    require_limit_when_offset_given(limit, offset)

    sources = await repository.list_sources(
        workspace_id, agent_id, limit=limit, offset=offset or 0,
        q=q, source_type=source_type, status=status,
    )
    # The SAME three filters — a total computed over the unfiltered set is
    # a lying paginator (§16.3).
    total = await repository.count_sources(
        workspace_id, agent_id, q=q, source_type=source_type, status=status
    )
    return {
        "sources": [
            await _source_payload(repository, workspace_id, agent_id, s) for s in sources
        ],
        "total": total,
    }


@router.post("/sources", status_code=201)
async def create_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    body: CreateSourceBody,
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)

    stored_crawl_config: dict[str, object] | None = None
    if body.source_type == "text":
        assert body.content is not None  # CreateSourceBody._validate enforces this for a text source
        content = body.content
    elif body.source_type == "url":
        # §16.1: a url source's version 1 is empty — the snapshot arrives
        # from a sync, not from the request body — and its config is
        # validated here, then written in create_source's single INSERT.
        content = ""
        assert body.crawl_config is not None  # CreateSourceBody._validate enforces this
        stored_crawl_config = _parsed_crawl_config(body.crawl_config, settings)
    else:
        content = _qa_to_content(body.qa or [])
    if len(content) > settings.knowledge_max_content_chars:
        raise _validation_error(
            ("body", "content"),
            f"content must not exceed {settings.knowledge_max_content_chars} characters",
        )

    source = await repository.create_source(
        workspace_id,
        agent_id,
        source_type=body.source_type,
        title=body.title,
        content=content,
        qa=_qa_to_repo_shape(body.qa),
        actor_user_id=membership.user_id,
        reason=body.reason,
        request_id=get_request_id(),
        crawl_config=stored_crawl_config,
    )
    return {"source": await _source_payload(repository, workspace_id, agent_id, source)}


@router.get("/sources/{source_id}")
async def get_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    membership=Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)
    source = await repository.get_source(workspace_id, agent_id, source_id)
    if source is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")

    versions = await repository.list_source_versions(workspace_id, agent_id, source_id)
    latest_id = versions[-1].id if versions else None
    return {
        "source": await _source_payload(repository, workspace_id, agent_id, source),
        "versions": [_serialize_version(v, include_content=(v.id == latest_id)) for v in versions],
    }


# TASK-0013 (§17.1): the two things a version can be to a reader. They are
# NOT interchangeable — §17.2 requires the UI to label them "Latest (not yet
# live)" and "Active (what the agent uses)" and never show one as the other.
_PREVIEW_WHICH = ("latest", "active")


@router.get("/sources/{source_id}/preview")
async def preview_source_version(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    which: str | None = None,
    membership=Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, object]:
    """§17.1 — first `KNOWLEDGE_PREVIEW_TEXT_MAX_CHARS` chars of the chosen
    version's extracted text, plus that version's number, so the UI can
    label latest and active without ever conflating them.

    The §6 rule "content is NOT echoed in lists; GET /sources/{sid}
    includes content of latest_version only" holds elsewhere; this route is
    that rule's narrow, capped exception, and the only place the *active*
    version's text is readable.

    EXP-0010: `which=active` resolves from `knowledge_sources
    .active_version_id` alone. Never "the newest row whose status is
    active", and never a fallback to latest when the pointer is unset — a
    fallback would render the staged draft under the "what the agent uses"
    label, which is exactly the lie §17.2 forbids. Absent pointer is a 409,
    not a substitution.

    A `flagged` scan status does not refuse here: §13.6 scopes its refusal
    to `GET .../versions/{vid}/download` (raw bytes), and §13.5 leaves a
    flagged active version serving. Reads only — like `retrieval_preview`
    and the `/storage` routes, this writes no audit event.
    """
    # Order matters: membership (the dependency) and then `_require_agent`
    # run BEFORE `which` is validated, so a non-member or a caller naming
    # another workspace's agent gets I2's 404 rather than a 422. Validating
    # the query param first would make a malformed `which` answer 422 where
    # a well-formed one answers 404 — a workspace-existence oracle.
    await _require_agent(repository, workspace_id, agent_id)
    if which not in _PREVIEW_WHICH:
        raise _validation_error(
            ("query", "which"),
            f"which must be one of: {', '.join(_PREVIEW_WHICH)}",
        )

    source = await repository.get_source(workspace_id, agent_id, source_id)
    if source is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")

    version: SourceVersionRow | None
    if which == "active":
        if source.active_version_id is None:
            raise ConflictError("This source has no active version yet.")
        version = await repository.get_source_version(
            workspace_id, agent_id, source_id, source.active_version_id
        )
        if version is None:
            # The pointer names a row that is not readable here: report the
            # same "no active version" conflict rather than quietly serving
            # a different version's text.
            raise ConflictError("This source has no active version yet.")
    else:
        versions = await repository.list_source_versions(workspace_id, agent_id, source_id)
        if not versions:
            raise ConflictError("This source has no versions yet.")
        version = versions[-1]

    # `content` is "" for a file version that is uploaded but not yet
    # parsed (INV-KNOW-0002) — a legitimate empty preview the UI renders as
    # "not parsed yet", never an error and never a fallback to another row.
    # The text comes from the DB column; INV-KNOW-0005 keeps the raw bytes
    # out of this path entirely (no BlobStore here).
    limit = settings.knowledge_preview_text_max_chars
    char_count = len(version.content)
    return {
        "which": which,
        "version": version.version,
        "version_id": str(version.id),
        "text": version.content[:limit],
        "truncated": char_count > limit,
        "char_count": char_count,
    }


@router.put("/sources/{source_id}")
async def update_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    body: UpdateSourceBody,
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)
    source = await repository.get_source(workspace_id, agent_id, source_id)
    if source is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")

    if body.qa is not None and source.source_type != "qa":
        raise _validation_error(("body", "qa"), "qa is not allowed for a text source")
    if body.content is not None and source.source_type != "text":
        raise _validation_error(("body", "content"), "content is not allowed for a qa source")
    if body.crawl_config is not None and source.source_type != "url":
        raise _validation_error(
            ("body", "crawl_config"),
            f"crawl_config is not allowed for a {source.source_type} source",
        )

    if body.crawl_config is not None:
        # §16.2: the crawl_config branch creates NO version and touches NO
        # active_version_id, so the agent keeps answering from what it
        # already has and the change binds the NEXT sync. It deliberately
        # does not fall through to `append_source_version` below.
        try:
            crawl_result = await repository.update_crawl_config(
                workspace_id,
                agent_id,
                source_id,
                crawl_config=_parsed_crawl_config(body.crawl_config, settings),
                actor_user_id=membership.user_id,
                reason=body.reason,
                request_id=get_request_id(),
            )
        except SourceDisabledError as exc:
            raise ConflictError("A disabled source cannot be edited.") from exc
        if crawl_result is None:
            raise NotFoundError(f"Knowledge source {source_id} was not found.")

    if body.content is not None or body.qa is not None:
        content = body.content if body.content is not None else _qa_to_content(body.qa or [])
        if len(content) > settings.knowledge_max_content_chars:
            raise _validation_error(
                ("body", "content"),
                f"content must not exceed {settings.knowledge_max_content_chars} characters",
            )
        try:
            new_version = await repository.append_source_version(
                workspace_id,
                agent_id,
                source_id,
                content=content,
                qa=_qa_to_repo_shape(body.qa),
                actor_user_id=membership.user_id,
                reason=body.reason,
                request_id=get_request_id(),
            )
        except SourceDisabledError as exc:
            raise ConflictError("A disabled source cannot be edited.") from exc
        if new_version is None:
            raise NotFoundError(f"Knowledge source {source_id} was not found.")

    if body.title is not None:
        try:
            title_result = await repository.update_source_title(
                workspace_id,
                agent_id,
                source_id,
                title=body.title,
                actor_user_id=membership.user_id,
                reason=body.reason,
                request_id=get_request_id(),
            )
        except SourceDisabledError as exc:
            raise ConflictError("A disabled source cannot be edited.") from exc
        if title_result is None:
            raise NotFoundError(f"Knowledge source {source_id} was not found.")

    refreshed = await repository.get_source(workspace_id, agent_id, source_id)
    assert refreshed is not None  # just mutated (or read) above under the same tenancy scope
    return {"source": await _source_payload(repository, workspace_id, agent_id, refreshed)}


@router.delete("/sources/{source_id}")
async def disable_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    body: DisableSourceBody = DisableSourceBody(),
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)
    try:
        result = await repository.disable_source(
            workspace_id,
            agent_id,
            source_id,
            actor_user_id=membership.user_id,
            reason=body.reason,
            request_id=get_request_id(),
        )
    except SourceAlreadyDisabledError as exc:
        raise ConflictError("This knowledge source is already disabled.") from exc
    if result is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")
    return {"source": await _source_payload(repository, workspace_id, agent_id, result)}


@router.post("/sources/{source_id}/train", status_code=202)
async def train_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    request: Request,
    body: TrainSourceBody = TrainSourceBody(),
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)

    # TASK-0012 (§13.1): the file-source 409 TASK-0011 put here is
    # withdrawn — a file source now enqueues a `train` job exactly like
    # `text|qa`; only the job's STAGES differ (§13.4, entirely inside
    # `ingestion_pipeline.run_claimed_job`). The chunkless-active trap
    # that 409 guarded (EXP-0010) is closed instead by §13.4's
    # `empty_extraction` failure, which never activates.

    if body.inject_failure and not (
        settings.knowledge_ingestion_failure_injection
        and settings.environment in (Environment.development, Environment.test)
    ):
        # Never silently ignored, never reachable in production: environment
        # is fixed at process start, so no request body a caller sends can
        # make this branch honour the opt-in outside development|test.
        raise _validation_error(
            ("body", "inject_failure"),
            "inject_failure is refused unless knowledge_ingestion_failure_injection is enabled "
            "and ENVIRONMENT is development or test.",
        )

    try:
        job = await repository.create_ingestion_job(
            workspace_id,
            agent_id,
            source_id,
            request_id=get_request_id(),
            actor_user_id=membership.user_id,
            max_attempts=settings.knowledge_job_max_attempts,
            queue=settings.knowledge_job_queue,
            inject_failure=body.inject_failure,
        )
    except SourceNotFoundError as exc:
        raise NotFoundError(f"Knowledge source {source_id} was not found.") from exc
    except SourceDisabledError as exc:
        raise ConflictError("A disabled source cannot be trained.") from exc
    except IngestionJobConflictError as exc:
        raise ConflictError("A training job is already queued or running for this source.") from exc

    if settings.knowledge_job_execution == "worker":
        # §11.3: "only when the mode is inline" does the route host the
        # pipeline in-request. In worker mode the row this handler just
        # inserted stays `queued` — a separate worker process claims and
        # runs it — so nothing further is constructed here (`tests/
        # invariants/test_knowledge_api_never_executes_jobs.py` and this
        # route's own offline call-log assertion both depend on this
        # branch never touching the runner).
        return {"job": _serialize_job(job)}

    # TASK-0012 (§13.4/§13.5): only a `source_type = 'file'` train job
    # actually needs these — unlike the worker (a long-lived process that
    # always has a `blob_store` in `WorkerDeps`), this per-request handler
    # is reached by every text|qa train too, and not every deployment/test
    # of this route configures `app.state.blob_store` (only the upload/
    # download routes previously needed it). Gated on the freshly-loaded
    # source's type rather than passed unconditionally, so a text|qa train
    # keeps working exactly as before this task.
    reloaded_source = await repository.get_source(workspace_id, agent_id, source_id)
    is_file_source = reloaded_source is not None and reloaded_source.source_type == "file"
    runner = InlineIngestionRunner(
        repository=repository,  # type: ignore[arg-type]
        embedding_provider=request.app.state.embedding_provider,
        chunker=FixedWindowChunkingStrategy(trace_id=get_request_id(), session_id=str(membership.user_id)),
        chunk_options=ChunkingOptions(
            strategy_name="fixed_window",
            window_size=settings.knowledge_chunk_window_chars,
            overlap=settings.knowledge_chunk_overlap_chars,
        ),
        workspace_id=workspace_id,
        agent_id=agent_id,
        actor_user_id=membership.user_id,
        request_id=get_request_id(),
        fail_injected=body.inject_failure,
        lease_seconds=settings.knowledge_job_lease_seconds,
        queue=settings.knowledge_job_queue,
        blob_store=get_blob_store(request) if is_file_source else None,
        malware_scanner=malware_scanner_for(settings) if is_file_source else None,
        parse_timeout_s=settings.knowledge_parse_timeout_s if is_file_source else None,
        parse_memory_mb=settings.knowledge_parse_memory_mb if is_file_source else None,
        parse_max_chars=settings.knowledge_parse_max_chars if is_file_source else None,
        parse_max_pages=settings.knowledge_parse_max_pages if is_file_source else None,
        parse_max_decompressed_bytes=settings.knowledge_parse_max_decompressed_bytes if is_file_source else None,
        parse_memory_enforcement=settings.knowledge_parse_memory_enforcement if is_file_source else None,
    )
    await runner.run(job.id)

    final_job = await repository.get_job(workspace_id, agent_id, job.id)
    assert final_job is not None  # the job this handler just created/ran, same tenancy scope
    return {"job": _serialize_job(final_job)}


@router.get("/jobs/{job_id}")
async def get_job(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    job_id: uuid.UUID,
    membership=Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)
    job = await repository.get_job(workspace_id, agent_id, job_id)
    if job is None:
        raise NotFoundError(f"Ingestion job {job_id} was not found.")
    return {"job": _serialize_job(job)}


@router.post("/sources/{source_id}/versions/{version_id}/rescan", status_code=202)
async def rescan_source_version(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    version_id: uuid.UUID,
    membership=Depends(require_membership("admin")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, object]:
    """§13.5: enqueue-only (INV-KNOW-0004 — this module imports no stage
    code either way). `404` for a version outside `(workspace_id,
    agent_id, source_id)` or a non-`file` version (`blob_id IS NULL`,
    identical shape `upload_source_version`'s own source_type check uses)
    — checked here, BEFORE `enqueue_rescan_job`, since that method only
    enforces tenancy on the SOURCE row (its own docstring). `409` while
    any job (train or rescan) is already open for the source — the
    kind-blind index (§13.1), surfaced by `enqueue_rescan_job` raising
    `IngestionJobConflictError` exactly like `create_ingestion_job`
    already does for train."""
    await _require_agent(repository, workspace_id, agent_id)
    version = await repository.get_source_version(workspace_id, agent_id, source_id, version_id)
    if version is None or version.blob_id is None:
        raise NotFoundError(f"Knowledge source version {version_id} was not found.")

    try:
        job = await repository.enqueue_rescan_job(
            workspace_id,
            agent_id,
            source_id,
            version_id,
            request_id=get_request_id(),
            actor_user_id=membership.user_id,
            max_attempts=settings.knowledge_job_max_attempts,
            queue=settings.knowledge_job_queue,
        )
    except SourceNotFoundError as exc:
        raise NotFoundError(f"Knowledge source {source_id} was not found.") from exc
    except IngestionJobConflictError as exc:
        raise ConflictError("A training or rescan job is already queued or running for this source.") from exc

    return {"job": _serialize_job(job)}


@router.post("/retrieval-preview")
async def retrieval_preview(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    body: RetrievalPreviewBody,
    request: Request,
    membership=Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)

    limit = body.limit if body.limit is not None else 10
    if limit < 1 or limit > settings.knowledge_preview_max_limit:
        raise _validation_error(
            ("body", "limit"),
            f"limit must be between 1 and {settings.knowledge_preview_max_limit}",
        )

    [embedding] = await request.app.state.embedding_provider.embed([body.query])
    chunks = await repository.retrieve(workspace_id, agent_id, embedding, limit=limit)

    # Provenance is joined per-chunk from the repository's own read paths
    # (no repository gap here — `get_source`/`get_source_version` already
    # carry title/source_type/version), cached per (source_id) /
    # (source_id, version_id) since a preview's chunks routinely share a
    # source. `retrieve` itself is side-effect free (§4) and this loop
    # only reads, so the whole route stays side-effect free.
    source_cache: dict[uuid.UUID, KnowledgeSourceRow | None] = {}
    version_cache: dict[uuid.UUID, SourceVersionRow | None] = {}

    results: list[dict[str, object]] = []
    for chunk in chunks:
        if chunk.source_id not in source_cache:
            source_cache[chunk.source_id] = await repository.get_source(
                workspace_id, agent_id, chunk.source_id
            )
        if chunk.source_version_id not in version_cache:
            version_cache[chunk.source_version_id] = await repository.get_source_version(
                workspace_id, agent_id, chunk.source_id, chunk.source_version_id
            )
        source = source_cache[chunk.source_id]
        version = version_cache[chunk.source_version_id]
        result: dict[str, object] = {
            "chunk_id": str(chunk.chunk_id),
            "text": chunk.text,
            # §4: cosine DISTANCE ascending is what `retrieve` orders
            # by; `score` is the similarity a caller expects to sort
            # descending by, so it is `1 - distance` here, not the
            # raw distance.
            "score": 1.0 - chunk.distance,
            "source": {
                "id": str(chunk.source_id),
                "title": source.title if source is not None else None,
                "source_type": source.source_type if source is not None else None,
                "version_id": str(chunk.source_version_id),
                "version": version.version if version is not None else None,
            },
        }
        # TASK-0015 (§15.5): a URL chunk carries its page's provenance; a
        # text/qa/file chunk carries no "page" key at all — absence, never
        # null. `retrieve`'s own membership join (§15.4) already restricts
        # `chunk.page_version_id` to the active snapshot, so no re-query is
        # needed here to enforce that guarantee.
        #
        # `RetrievedChunkRow`'s own contract is that the three provenance
        # fields are set together (all `None` for a non-URL chunk, all
        # populated for a URL chunk) — never independently. The guard
        # below checks all three explicitly rather than trusting that
        # contract and dereferencing just one or two of them: a
        # repository that ever breaks it should make `page` absent, not
        # emit a null member inside a present `page` object (review
        # advisory on TASK-0015.5).
        if (
            chunk.page_version_id is not None
            and chunk.page_canonical_url is not None
            and chunk.page_fetched_at is not None
        ):
            result["page"] = {
                "canonical_url": chunk.page_canonical_url,
                "page_version_id": str(chunk.page_version_id),
                "fetched_at": chunk.page_fetched_at.isoformat(),
            }
        results.append(result)

    return {"chunks": results}


# --- TASK-0011: file storage foundation (§12, ADR 0039) ---------------------


class _MidStreamOverrun(Exception):
    """Internal sentinel raised from inside `_on_file_chunk` when the
    file part's bytes exceed either the declared `Content-Length` or
    `KNOWLEDGE_UPLOAD_MAX_BYTES` — caught by `_stream_upload` to run the
    §12.3 step 6 release path, never allowed to reach a caller as a bare
    exception."""


async def _abort_writer(writer_cm: Any) -> None:
    """Exits `blob_store.open_write`'s context manager WITH an exception,
    which is what makes `LocalBlobStore.open_write` (`ports/blob_store.py`'s
    own contract) delete the partial temp object itself — this function
    never calls `blob_store.delete` a second time; that would be redundant
    with the adapter's own abort-on-exception cleanup, not a second
    safety net worth the extra parameter."""
    try:
        await writer_cm.__aexit__(RuntimeError, RuntimeError("upload aborted"), None)
    except Exception:  # noqa: BLE001 - best-effort cleanup, never masks the original refusal
        pass


async def _stream_upload(
    *,
    request: Request,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    membership: Any,
    repository: WorkspaceAgentRepository,
    settings: Settings,
    blob_store: BlobStore,
) -> tuple[dict[str, str], BlobRow, str, str]:
    """Contracts §12.3 steps 1-4 (pre-read refusals through
    `mark_blob_written`), shared by the POST and PUT upload routes below.
    Returns `(fields, blob, file_name, mime_type)` on success — `blob` is
    the WRITTEN row (post `mark_blob_written`; its `.key` is what the
    caller's `rename=` callback passes to `blob_store.rename`), and
    `file_name` is already `normalise_filename`d.
    Every refusal path releases the reservation (`release_blob`, which
    writes the `knowledge_source.upload_refused` audit event with EXACTLY
    `{reason_kind, byte_size, mime_declared}` — never the filename) before
    raising; the temp object's own deletion is the blob-store writer's
    own abort-on-exception behaviour (`_abort_writer` above), not a
    second explicit `blob_store.delete` call here."""
    content_length_header = request.headers.get("content-length")
    content_length: int | None = None
    if content_length_header is not None:
        try:
            content_length = int(content_length_header)
        except ValueError:
            content_length = None
    if content_length is None or content_length < 0:
        raise LengthRequiredError(translate(IngestionFailureKind.LENGTH_REQUIRED, get_request_id()))
    if content_length > settings.knowledge_upload_max_bytes:
        raise UploadTooLargeError(translate(IngestionFailureKind.UPLOAD_TOO_LARGE, get_request_id()))

    assert content_length is not None  # narrowed above; mypy needs the explicit assert

    upload_state: dict[str, Any] = {}

    async def _on_file_start(file_part: ParsedFilePart) -> None:
        declared_content_type = file_part.content_type or "application/octet-stream"
        try:
            blob = await repository.reserve_blob(
                workspace_id,
                agent_id,
                expected_bytes=content_length,
                content_type=declared_content_type,
                quota_bytes=settings.knowledge_storage_quota_bytes,
            )
        except StorageQuotaExceededError as exc:
            raise StorageQuotaExceededHttpError(
                translate(IngestionFailureKind.STORAGE_QUOTA_EXCEEDED, get_request_id())
            ) from exc
        upload_state["blob"] = blob
        upload_state["declared_file_name"] = file_part.file_name
        upload_state["declared_content_type"] = declared_content_type
        upload_state["hasher"] = hashlib.sha256()
        upload_state["written_bytes"] = 0
        writer_cm = blob_store.open_write(temp_key_for(blob.key))
        upload_state["writer_cm"] = writer_cm
        upload_state["writer"] = await writer_cm.__aenter__()

    async def _on_file_chunk(chunk: bytes) -> None:
        written = upload_state["written_bytes"] + len(chunk)
        if written > content_length or written > settings.knowledge_upload_max_bytes:
            raise _MidStreamOverrun()
        upload_state["written_bytes"] = written
        upload_state["hasher"].update(chunk)
        await upload_state["writer"].write(chunk)

    async def _release_after_writer_abort(reason_kind: str) -> None:
        writer_cm = upload_state.get("writer_cm")
        if writer_cm is not None:
            await _abort_writer(writer_cm)
        blob = upload_state.get("blob")
        if blob is not None:
            await repository.release_blob(
                blob.id,
                reason_kind=reason_kind,
                byte_size=upload_state.get("written_bytes", 0),
                mime_declared=upload_state.get("declared_content_type", ""),
                actor_user_id=membership.user_id,
                request_id=get_request_id(),
            )

    try:
        fields = await stream_multipart_file(
            request,
            max_field_bytes=_MAX_UPLOAD_FIELD_BYTES,
            on_file_start=_on_file_start,
            on_file_chunk=_on_file_chunk,
        )
    except _MidStreamOverrun:
        await _release_after_writer_abort(IngestionFailureKind.UPLOAD_TOO_LARGE)
        raise UploadTooLargeError(translate(IngestionFailureKind.UPLOAD_TOO_LARGE, get_request_id())) from None
    except MultipartInvalidError as exc:
        await _release_after_writer_abort(IngestionFailureKind.MULTIPART_INVALID)
        raise MultipartInvalidHttpError(
            translate(IngestionFailureKind.MULTIPART_INVALID, get_request_id())
        ) from exc

    blob = upload_state["blob"]
    await upload_state["writer_cm"].__aexit__(None, None, None)
    written = await repository.mark_blob_written(
        blob.id, actual_bytes=upload_state["written_bytes"], sha256=upload_state["hasher"].hexdigest()
    )
    file_name = normalise_filename(
        upload_state.get("declared_file_name"), max_chars=settings.knowledge_filename_max_chars
    )
    return fields, written, file_name, upload_state["declared_content_type"]


@router.post("/sources/upload", status_code=201)
async def upload_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    request: Request,
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
    blob_store: BlobStore = Depends(get_blob_store),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)

    fields, blob, file_name, mime_type = await _stream_upload(
        request=request,
        workspace_id=workspace_id,
        agent_id=agent_id,
        membership=membership,
        repository=repository,
        settings=settings,
        blob_store=blob_store,
    )

    raw_title = fields.get("title")
    if raw_title is None or not raw_title.strip():
        # The blob was already written by the time a multipart body's
        # fields are fully known (streaming order, module docstring) —
        # release it the same way any other post-write refusal does
        # rather than leaving it dangling for the reconciler.
        await blob_store.delete(temp_key_for(blob.key))
        await repository.release_blob(
            blob.id,
            reason_kind=IngestionFailureKind.MULTIPART_INVALID,
            byte_size=blob.actual_bytes or 0,
            mime_declared=mime_type,
            actor_user_id=membership.user_id,
            request_id=get_request_id(),
        )
        raise _validation_error(("body", "title"), "title is required and must not be blank")
    title = _reject_blank(raw_title)

    try:
        source = await repository.finalize_file_source(
            workspace_id,
            agent_id,
            blob_id=blob.id,
            title=title,
            file_name=file_name,
            mime_type=mime_type,
            actor_user_id=membership.user_id,
            reason=fields.get("reason"),
            request_id=get_request_id(),
            rename=lambda: blob_store.rename(temp_key_for(blob.key), blob.key),
        )
    except BlobNotAvailableError as exc:
        raise BlobNotAvailableHttpError(translate(IngestionFailureKind.BLOB_NOT_AVAILABLE, get_request_id())) from exc
    return {"source": await _source_payload(repository, workspace_id, agent_id, source)}


@router.put("/sources/{source_id}/upload")
async def upload_source_version(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    request: Request,
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
    blob_store: BlobStore = Depends(get_blob_store),
) -> dict[str, object]:
    await _require_agent(repository, workspace_id, agent_id)
    existing = await repository.get_source(workspace_id, agent_id, source_id)
    if existing is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")
    if existing.disabled_at is not None or existing.source_type != "file":
        raise ConflictError("This source cannot accept a new file upload.")

    fields, blob, file_name, mime_type = await _stream_upload(
        request=request,
        workspace_id=workspace_id,
        agent_id=agent_id,
        membership=membership,
        repository=repository,
        settings=settings,
        blob_store=blob_store,
    )

    try:
        version = await repository.finalize_file_version(
            workspace_id,
            agent_id,
            source_id,
            blob_id=blob.id,
            file_name=file_name,
            mime_type=mime_type,
            actor_user_id=membership.user_id,
            reason=fields.get("reason"),
            request_id=get_request_id(),
            rename=lambda: blob_store.rename(temp_key_for(blob.key), blob.key),
        )
    except BlobNotAvailableError as exc:
        raise BlobNotAvailableHttpError(translate(IngestionFailureKind.BLOB_NOT_AVAILABLE, get_request_id())) from exc
    except SourceDisabledError as exc:
        raise ConflictError("A disabled source cannot be edited.") from exc
    if version is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")

    refreshed = await repository.get_source(workspace_id, agent_id, source_id)
    assert refreshed is not None  # just mutated above under the same tenancy scope
    return {"source": await _source_payload(repository, workspace_id, agent_id, refreshed)}


@router.get("/sources/{source_id}/versions/{version_id}/download")
async def download_source_version(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    version_id: uuid.UUID,
    membership=Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    blob_store: BlobStore = Depends(get_blob_store),
) -> StreamingResponse:
    """§12.5: the version must belong to `(workspace_id, agent_id,
    source_id)` or the response is the identical 404 a nonexistent agent
    returns; only a `finalized` blob is served (409 `blob_not_available`
    otherwise). `repository.begin_download` does the state check, the
    `FOR SHARE` read, and the `knowledge_source.download` audit write all
    in one transaction BEFORE this handler streams a single byte. A
    missing object AFTER that state check (the reconciler's `orphaned`
    transition races a download that already passed the state check) is
    this handler's own 404, logged with the request id, never a
    traceback."""
    await _require_agent(repository, workspace_id, agent_id)
    try:
        version, blob = await repository.begin_download(
            workspace_id,
            agent_id,
            source_id,
            version_id,
            actor_user_id=membership.user_id,
            request_id=get_request_id(),
        )
    except SourceNotFoundError as exc:
        raise NotFoundError(f"Knowledge source version {version_id} was not found.") from exc
    except BlobNotAvailableError as exc:
        raise BlobNotAvailableHttpError(
            translate(IngestionFailureKind.BLOB_NOT_AVAILABLE, get_request_id())
        ) from exc

    stat = await blob_store.stat(blob.key)
    if stat is None:
        raise NotFoundError(f"Knowledge source version {version_id} was not found.")

    mime_type = version.mime_type or "application/octet-stream"
    byte_size = blob.actual_bytes or 0

    return StreamingResponse(
        blob_store.open_read(blob.key),
        media_type=mime_type,
        headers={
            "Content-Length": str(byte_size),
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": content_disposition_attachment(version.file_name or "upload"),
        },
    )


@router.get("/storage")
async def agent_storage(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    membership=Depends(require_membership("viewer")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    """§12.7 agent scope: `{finalized_bytes, version_count}` — finalized
    rows only, this agent only. Read-only, no audit event."""
    await _require_agent(repository, workspace_id, agent_id)
    summary = await repository.agent_storage_summary(workspace_id, agent_id)
    return {"finalized_bytes": summary.finalized_bytes, "version_count": summary.version_count}
