"""TASK-0012 group (c) (`docs/specs/phase2-contracts.md` §13.4 steps 2-5,
ADR 0041 decisions 4/6): `file_processing.process_file_bytes_for_version`
— the read+scan+parse+sanitize orchestration that does NOT touch the
repository (group (d) wires the actual `record_scan_result`/
`record_parse_result`/`mark_job_failed` calls from the `ProcessedFile`
this module returns).

`_FakeBlobStore` implements just enough of `BlobStore` (`open_read`) for
these tests; `_FakeScanner` implements `MalwareScanner` with a
canned/counting `scan`."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import AsyncContextManager, AsyncIterator, TypedDict

from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind
from enterprise_support_agent.adapters.knowledge.file_processing import (
    ProcessedFile,
    process_file_bytes_for_version,
)
from enterprise_support_agent.adapters.knowledge.parser_sandbox import ParseError
from enterprise_support_agent.ports.blob_store import BlobStat, BlobWriter
from enterprise_support_agent.ports.malware_scanner import ScanResult, ScanStatus

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "files"


class _Limits(TypedDict):
    parse_timeout_s: int
    parse_memory_mb: int
    parse_max_chars: int
    parse_max_pages: int
    parse_max_decompressed_bytes: int
    parse_memory_enforcement: str


_DEFAULT_LIMITS: _Limits = {
    "parse_timeout_s": 10,
    "parse_memory_mb": 256,
    "parse_max_chars": 100_000,
    "parse_max_pages": 50,
    "parse_max_decompressed_bytes": 1_000_000,
    # §13.3 memory enforcement policy: this dev host cannot install a
    # memory rlimit at all (verified in test_parser_sandbox.py); "none"
    # is what `Settings` licenses outside production for exactly this
    # case.
    "parse_memory_enforcement": "none",
}


class _FakeBlobStore:
    """Only `open_read` is exercised by `process_file_bytes_for_version`
    -- the rest of `BlobStore`'s surface is implemented here purely so
    this fake structurally satisfies the `BlobStore` Protocol (mypy's
    structural check over the full method set), never called by the
    function under test."""

    def __init__(self, data: bytes, *, chunk_size: int = 16) -> None:
        self._data = data
        self._chunk_size = chunk_size

    def open_write(self, key: str) -> AsyncContextManager[BlobWriter]:
        raise NotImplementedError("not exercised by process_file_bytes_for_version")

    def open_read(self, key: str) -> AsyncIterator[bytes]:
        data = self._data
        chunk_size = self._chunk_size

        async def _iter() -> AsyncIterator[bytes]:
            for i in range(0, len(data), chunk_size):
                yield data[i : i + chunk_size]

        return _iter()

    async def rename(self, src: str, dst: str) -> None:
        raise NotImplementedError("not exercised by process_file_bytes_for_version")

    async def delete(self, key: str) -> None:
        raise NotImplementedError("not exercised by process_file_bytes_for_version")

    async def stat(self, key: str) -> BlobStat | None:
        raise NotImplementedError("not exercised by process_file_bytes_for_version")


class _FakeScanner:
    def __init__(self, result: ScanResult) -> None:
        self._result = result
        self.scan_call_count = 0

    async def scan(self, data: bytes) -> ScanResult:
        self.scan_call_count += 1
        return self._result


def _clean_scanner() -> _FakeScanner:
    return _FakeScanner(ScanResult(status=ScanStatus.CLEAN, engine="none", signature_version=None))


def test_processing_buffers_at_most_byte_size_and_rejects_a_longer_stream() -> None:
    data = b"x" * 100
    store = _FakeBlobStore(data)
    scanner = _clean_scanner()

    async def _run() -> ProcessedFile:
        return await process_file_bytes_for_version(
            store,
            "some/key",
            "text/plain",
            50,  # declared byte_size is smaller than the actual stream
            scanner,
            parse=True,
            **_DEFAULT_LIMITS,
        )

    result = asyncio.run(_run())
    assert result.scan is None
    assert result.text is None
    assert isinstance(result.error, ParseError)
    assert result.error.kind == IngestionFailureKind.INTERNAL
    # The scanner is never reached -- the stream was rejected first.
    assert scanner.scan_call_count == 0


def test_flagged_scan_stops_before_the_parser_is_called() -> None:
    data = (FIXTURES / "eicar.txt").read_bytes()
    store = _FakeBlobStore(data)
    scanner = _FakeScanner(ScanResult(status=ScanStatus.FLAGGED, engine="clamd", signature_version="1"))

    async def _run() -> ProcessedFile:
        return await process_file_bytes_for_version(
            store,
            "some/key",
            "text/plain",
            len(data),
            scanner,
            parse=True,
            **_DEFAULT_LIMITS,
        )

    result = asyncio.run(_run())
    assert result.scan is not None and result.scan.status == ScanStatus.FLAGGED
    assert result.text is None
    assert isinstance(result.error, ParseError)
    assert result.error.kind == IngestionFailureKind.MALWARE_FLAGGED
    assert scanner.scan_call_count == 1


def test_empty_text_after_sanitize_is_empty_extraction() -> None:
    # Content that is ENTIRELY PII: after sanitize() redacts it, nothing
    # but a bracketed placeholder... but sanitize's placeholders are
    # non-empty, so use whitespace-only content instead, which decodes
    # to non-empty text but sanitizes/strips to empty.
    data = b"   \n\t  \n"
    store = _FakeBlobStore(data)
    scanner = _clean_scanner()

    async def _run() -> ProcessedFile:
        return await process_file_bytes_for_version(
            store,
            "some/key",
            "text/plain",
            len(data),
            scanner,
            parse=True,
            **_DEFAULT_LIMITS,
        )

    result = asyncio.run(_run())
    assert result.text is None
    assert isinstance(result.error, ParseError)
    assert result.error.kind == IngestionFailureKind.EMPTY_EXTRACTION


def test_extracted_text_crosses_sanitize_before_return() -> None:
    data = b"Contact me at person@example.com for details.\n"
    store = _FakeBlobStore(data)
    scanner = _clean_scanner()

    async def _run() -> ProcessedFile:
        return await process_file_bytes_for_version(
            store,
            "some/key",
            "text/plain",
            len(data),
            scanner,
            parse=True,
            **_DEFAULT_LIMITS,
        )

    result = asyncio.run(_run())
    assert result.error is None
    assert result.text is not None
    assert "person@example.com" not in result.text
    assert "[REDACTED_EMAIL]" in result.text
