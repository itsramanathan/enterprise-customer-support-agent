"""Read + scan + parse + sanitize orchestration for a file source's train
job (TASK-0012, `docs/specs/phase2-contracts.md` §13.4 steps 2-5, ADR
0041 decisions 4/6). `process_file_bytes_for_version` is the SECOND and
LAST `open_read` caller under `src/` (INV-KNOW-0005's allowlist gains
this module in this same group) and does NOT touch the repository —
group (d)'s pipeline stage calls `record_scan_result`/
`record_parse_result`/`mark_job_failed` itself from the typed
`ProcessedFile` this function returns.

Every limit is a REQUIRED keyword parameter (no defaults) — the caller
(the train pipeline) always passes them from `Settings`, never a literal
at this call site (ADR 0041 decision 8)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind
from enterprise_support_agent.adapters.knowledge.parser_policy import check_policy
from enterprise_support_agent.adapters.knowledge.parser_sandbox import (
    DETAIL_STREAM_OVERRUN,
    ParseError,
    parse_in_child,
)
from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize
from enterprise_support_agent.ports.blob_store import BlobStore
from enterprise_support_agent.ports.malware_scanner import MalwareScanner, ScanResult, ScanStatus

__all__ = ["ProcessedFile", "process_file_bytes_for_version"]


@dataclass(frozen=True)
class ProcessedFile:
    """The typed result group (d)'s pipeline stage consumes. `scan` is
    `None` only when the byte-buffering guard itself refused the stream
    before the scanner ever ran (the dispatch brief's shorthand
    `{scan: ScanResult, ...}` is widened to `ScanResult | None` here for
    exactly that one early-exit path — documented deviation, not an
    omission: every other exit path always carries the `ScanResult` the
    scanner actually returned, flagged or not). `text` is the sanitized
    extracted text on success, `None` on any failure; `error` is `None`
    on success, the one `ParseError` that stopped processing otherwise.
    Exactly one of `text`/`error` is non-`None`."""

    scan: ScanResult | None
    text: str | None
    error: ParseError | None

    # Review fix (TASK-0012 group (d) follow-up, 2026-08-29): the
    # ORIGINAL docstring's "exactly one of text/error is non-None" holds
    # only when the caller asked for a parse (`parse=True`). A
    # `parse=False` call (a re-claim whose version already has content,
    # or ANY `rescan` job) that isn't flagged returns BOTH `text=None`
    # and `error=None` — there is no parse result to report either way,
    # by design, not by omission.


async def _buffer_at_most(blob_store: BlobStore, blob_key: str, *, byte_size: int) -> bytes | None:
    """§13.4 step 2: "buffers at most `byte_size` bytes in worker memory
    and rejects a longer stream". Stops reading as soon as the running
    total exceeds `byte_size` rather than draining the rest of the
    stream first — `None` signals the reject; the caller turns that into
    an `internal` `ParseError` (this bounded buffering in the worker is
    the one recorded exception to the streaming posture, ADR 0041
    decision 6)."""
    buf = bytearray()
    async for chunk in blob_store.open_read(blob_key):
        buf.extend(chunk)
        if len(buf) > byte_size:
            return None
    return bytes(buf)


async def process_file_bytes_for_version(
    blob_store: BlobStore,
    blob_key: str,
    version_mime_type: str,
    version_byte_size: int,
    scanner: MalwareScanner,
    *,
    parse: bool,
    parse_timeout_s: int,
    parse_memory_mb: int,
    parse_max_chars: int,
    parse_max_pages: int,
    parse_max_decompressed_bytes: int,
    parse_memory_enforcement: str,
) -> ProcessedFile:
    """§13.4 steps 2-5, exactly. `blob_key` is the version's finalized
    blob's storage key (from the `BlobRow` the caller already resolved —
    a `SourceVersionRow.blob_id` is the *ledger* row's id, not an object
    key, so the caller must resolve and pass the key; this function never
    touches the repository to do that itself); `version_mime_type`/
    `version_byte_size` are the two `SourceVersionRow` fields this stage
    actually needs. Never raises for an ordinary processing failure —
    every failure this function can produce is returned as
    `ProcessedFile.error`, for the caller to route through
    `mark_job_failed`/`errors.translate` exactly like any other
    `IngestionFailureKind`.

    Review fix (TASK-0012 group (d) follow-up, 2026-08-29): `parse` is a
    REQUIRED keyword (no default — same "no silently-substituted default"
    discipline every limit here already follows). §13.4 step 4: "if the
    row's content <> '' (a re-claim after an earlier claimant parsed),
    skip to 6" means skip PARSING, not skip calling this function again —
    the scan (step 3) still runs every claim, but with `parse=False` the
    policy check and `parse_in_child` are never reached: the hostile
    bytes are never handed to the parser a second time. The caller passes
    `parse=False` for a re-claim whose version already has content, and
    for every `rescan` job (§13.5: "steps 1-3 only")."""
    data = await _buffer_at_most(blob_store, blob_key, byte_size=version_byte_size)
    if data is None:
        return ProcessedFile(
            scan=None,
            text=None,
            error=ParseError(kind=IngestionFailureKind.INTERNAL, detail=DETAIL_STREAM_OVERRUN),
        )

    scan_result = await scanner.scan(data)
    if scan_result.status == ScanStatus.FLAGGED:
        # §13.4 step 3: "the parser never sees the bytes."
        return ProcessedFile(
            scan=scan_result,
            text=None,
            error=ParseError(kind=IngestionFailureKind.MALWARE_FLAGGED, detail=0),
        )

    if not parse:
        # Scan-only call (re-claim with content already written, or any
        # rescan job) — never reaches policy/parse_in_child below.
        return ProcessedFile(scan=scan_result, text=None, error=None)

    # Review fix (2026-08-29): PDF encryption/page-count checks moved
    # into parse_in_child's isolated child (they require opening the PDF
    # with pypdf); check_policy is BYTES-ONLY now, so there is no
    # separate page-limit call here any more.
    policy_error = check_policy(data, version_mime_type, max_decompressed_bytes=parse_max_decompressed_bytes)
    if policy_error is not None:
        return ProcessedFile(scan=scan_result, text=None, error=policy_error)

    # `parse_in_child` is a blocking call (it `Process.join()`s up to
    # `timeout_s`): offloaded to a thread so this coroutine never blocks
    # the worker's event loop for the parse's whole wall-clock budget.
    parsed = await asyncio.to_thread(
        parse_in_child,
        data,
        version_mime_type,
        timeout_s=parse_timeout_s,
        memory_mb=parse_memory_mb,
        max_chars=parse_max_chars,
        max_pages=parse_max_pages,
        max_decompressed_bytes=parse_max_decompressed_bytes,
        memory_enforcement=parse_memory_enforcement,
    )
    if isinstance(parsed, ParseError):
        return ProcessedFile(scan=scan_result, text=None, error=parsed)

    sanitized = sanitize(parsed)
    if not sanitized.strip():
        return ProcessedFile(
            scan=scan_result,
            text=None,
            error=ParseError(kind=IngestionFailureKind.EMPTY_EXTRACTION, detail=0),
        )
    return ProcessedFile(scan=scan_result, text=sanitized, error=None)
