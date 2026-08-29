"""Streaming multipart/form-data parser (TASK-0011, `docs/specs/
phase2-contracts.md` §12.3 step 3). Drives `python_multipart.multipart.
MultipartParser`'s raw callback API from `request.stream()` directly —
NEVER `request.form()` and NEVER `fastapi.UploadFile` (Starlette would
spool the whole body into memory/a temp file before either is usable,
defeating the mid-stream size enforcement §12.3 requires). Pinned
dependency: `python-multipart`'s `python_multipart` import path — `import
multipart` is that same package's own deprecated compatibility shim (it
warns `PendingDeprecationWarning` on import; see its `__init__.py`), so
this module never imports it.

The synchronous callback API is bridged to the caller's async sink
WITHOUT a queue or a background task: `MultipartParser.write(chunk)`
processes one network chunk to completion before returning, invoking
every callback for that chunk synchronously — so `on_part_data` only
ever APPENDS the file part's bytes to a plain list, and this module's own
driving loop awaits `on_file_chunk(...)` for each buffered piece
immediately after `write()` returns, before reading the next network
chunk. One task, no concurrency, no half-delivered chunk sitting in a
queue if the caller's `on_file_chunk` raises mid-drain.

Exactly one `file` part (a `Content-Disposition` part with a `filename`
parameter) is accepted; every other part is a small, bounded FORM FIELD
(`max_field_bytes` each) returned in the `fields` dict. Zero or more than
one file part, a missing/unrecognized boundary, any parser framing error,
a part with no `name`, an oversized field, or a body that ends before the
parser reaches its terminal state — every one of these is
`MultipartInvalidError`, which the route (group c) maps to `422
multipart_invalid`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable

from fastapi import Request
from python_multipart.exceptions import FormParserError, MultipartParseError
from python_multipart.multipart import MultipartParser, MultipartState, parse_options_header

__all__ = ["MultipartInvalidError", "ParsedFilePart", "stream_multipart_file"]


class MultipartInvalidError(Exception):
    """Raised for a missing/invalid boundary, malformed multipart
    framing, a part missing its Content-Disposition `name`, an oversized
    non-file field, zero file parts, more than one file part, or a body
    that ends without reaching the parser's terminal state. Distinct from
    any exception the caller's own `on_file_chunk` raises (e.g. an
    over-declared-bytes abort) — this module never catches that one, it
    propagates straight out of `stream_multipart_file`."""


@dataclass(frozen=True)
class ParsedFilePart:
    """The single `file` part's declared identity — never its bytes,
    which the caller already consumed via `on_file_chunk` by the time
    this is returned."""

    file_name: str | None
    content_type: str | None


def _extract_boundary(content_type_header: str | None) -> bytes:
    if not content_type_header:
        raise MultipartInvalidError("Missing Content-Type header for a multipart upload.")
    ctype, options = parse_options_header(content_type_header)
    if ctype != b"multipart/form-data":
        raise MultipartInvalidError("Content-Type is not multipart/form-data.")
    boundary = options.get(b"boundary")
    if not boundary:
        raise MultipartInvalidError("multipart/form-data body is missing its boundary parameter.")
    return boundary


async def stream_multipart_file(
    request: Request,
    *,
    max_field_bytes: int,
    on_file_start: Callable[[ParsedFilePart], Awaitable[None]],
    on_file_chunk: Callable[[bytes], Awaitable[None]],
) -> dict[str, str]:
    """Drives the parser from `request.stream()` to completion. Returns
    the small non-file fields (`{name: value}`, each capped at
    `max_field_bytes`).

    `on_file_start` is awaited EXACTLY ONCE, as soon as the file part's
    headers are parsed and BEFORE any of its body bytes are delivered —
    this is where the caller (the upload route) reserves storage now that
    it knows the declared content-type (contracts §12.3 step 2 needs the
    part's `Content-Type` header, which only becomes available once
    headers finish parsing; step 2 still happens strictly before any
    FILE BODY byte is streamed, which is the property §12.3 actually
    requires).

    `on_file_chunk` is awaited once per chunk of the file part's raw
    bytes, in arrival order, always after `on_file_start` has completed
    — the caller does its own byte counting/hashing/size enforcement
    inside it and aborts by raising; neither callback's exception is
    caught here, so the caller's own except block (temp-object delete,
    reservation release) runs around this call, not inside the parser's
    callback machinery."""
    boundary = _extract_boundary(request.headers.get("content-type"))

    fields: dict[str, str] = {}
    file_part: ParsedFilePart | None = None
    file_part_count = 0

    header_name_chunks: list[bytes] = []
    header_value_chunks: list[bytes] = []
    headers: dict[bytes, bytes] = {}
    current_field_name: bytes | None = None
    current_is_file = False
    current_field_chunks: list[bytes] = []
    current_field_size = 0
    # Buffered FILE bytes from `on_part_data`, drained into `on_file_chunk`
    # right after each `write()` call returns — see module docstring.
    pending_file_chunks: list[bytes] = []

    def on_part_begin() -> None:
        nonlocal current_field_name, current_is_file, current_field_chunks, current_field_size, headers
        headers = {}
        current_field_name = None
        current_is_file = False
        current_field_chunks = []
        current_field_size = 0

    def on_header_field(data: bytes, start: int, end: int) -> None:
        header_name_chunks.append(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        header_value_chunks.append(data[start:end])

    def on_header_end() -> None:
        headers[b"".join(header_name_chunks).lower()] = b"".join(header_value_chunks)
        header_name_chunks.clear()
        header_value_chunks.clear()

    def on_headers_finished() -> None:
        nonlocal current_field_name, current_is_file, file_part, file_part_count
        content_disposition = headers.get(b"content-disposition")
        _disp, options = parse_options_header(
            content_disposition.decode("latin-1") if content_disposition is not None else None
        )
        name = options.get(b"name")
        if name is None:
            raise MultipartInvalidError("A multipart part is missing its Content-Disposition name.")
        current_field_name = name
        filename = options.get(b"filename")
        if filename is not None:
            current_is_file = True
            file_part_count += 1
            if file_part_count > 1:
                raise MultipartInvalidError("More than one file part was sent.")
            content_type_header = headers.get(b"content-type")
            file_part = ParsedFilePart(
                file_name=filename.decode("latin-1"),
                content_type=(content_type_header.decode("latin-1") if content_type_header is not None else None),
            )

    def on_part_data(data: bytes, start: int, end: int) -> None:
        nonlocal current_field_size
        chunk = data[start:end]
        if current_is_file:
            pending_file_chunks.append(chunk)
            return
        current_field_size += len(chunk)
        if current_field_size > max_field_bytes:
            raise MultipartInvalidError("A form field exceeded the maximum allowed size.")
        current_field_chunks.append(chunk)

    def on_part_end() -> None:
        if not current_is_file and current_field_name is not None:
            fields[current_field_name.decode("latin-1")] = b"".join(current_field_chunks).decode(
                "utf-8", errors="replace"
            )

    parser = MultipartParser(
        boundary,
        callbacks={
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )

    file_start_called = False

    async def _maybe_start_file() -> None:
        nonlocal file_start_called
        if file_part is not None and not file_start_called:
            file_start_called = True
            await on_file_start(file_part)

    async def _drain_pending_file_chunks() -> None:
        if not pending_file_chunks:
            return
        to_send = pending_file_chunks[:]
        pending_file_chunks.clear()
        for piece in to_send:
            await on_file_chunk(piece)

    try:
        async for network_chunk in request.stream():
            parser.write(network_chunk)
            # Order matters: `on_file_start` (reserve) must complete
            # before any bytes this SAME network chunk already buffered
            # for the file part are drained into `on_file_chunk`.
            await _maybe_start_file()
            await _drain_pending_file_chunks()
    except (MultipartParseError, FormParserError) as exc:
        raise MultipartInvalidError(f"Malformed multipart body: {exc}") from exc

    await _maybe_start_file()
    await _drain_pending_file_chunks()

    if parser.state != MultipartState.END:
        # `MultipartParser.finalize()` is currently a documented no-op in
        # python-multipart (its own docstring: "does not currently ...
        # verify"), so this module does the check itself: a body that
        # stops before the parser's terminal state is a truncated/
        # malformed request, not a short file.
        raise MultipartInvalidError("multipart body ended before the terminal boundary was reached.")

    if file_part is None:
        raise MultipartInvalidError("No file part was found in the multipart body.")

    return fields
