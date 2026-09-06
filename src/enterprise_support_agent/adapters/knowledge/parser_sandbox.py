"""Isolated parser child process (TASK-0012, `docs/specs/
phase2-contracts.md` §13.3, ADR 0041 decision 2): "The parser is a
separate address space with explicit ceilings whose only output is a
typed value." `subprocess`, `multiprocessing` and `resource` are
imported ONLY in this module under `adapters/knowledge/` and `api/` —
`tests/invariants/test_knowledge_parser_isolation.py` pins that
statically.

One child per call, from a `multiprocessing.get_context("spawn")`
context — never fork, so the child inherits no open sockets, no
connection pool, no `Settings` object. `_child_entry` (the spawn
target, module-level so it can be pickled by name) receives ONLY
`(data: bytes, mime_type: str, memory_mb: int, cpu_timeout_s: int,
max_pages: int, max_decompressed_bytes: int)` over the `Process`'s own
argument-pickling — never a `BlobStore`, a DSN, or a `Settings` instance
— and sets `resource.setrlimit(RLIMIT_AS)`/`setrlimit(RLIMIT_CPU)`
BEFORE importing any parser library, so a library's own import-time
allocations happen strictly under the ceiling. `_extract_text` (the
per-mime-type dispatch that imports `pypdf`/`python-docx`/`openpyxl`/
`defusedxml`/`beautifulsoup4`) is the only place those five libraries are
imported anywhere in this module tree that runs inside the child.

Two test-only synthetic MIME types (`_TEST_MIME_*` below) let
`tests/api/test_parser_sandbox.py` exercise the timeout/memory/crash
paths deterministically without needing a crafted malicious PDF/ZIP to
reliably reproduce a wall-clock hang or an OOM — the same "injectable
seam" shape `adapters/knowledge/errors.py`'s `IngestionFailureInjected`
already uses for the ingestion runner. `parser_policy.ALLOWED_MIME_TYPES`
never includes these, so a real train job can never reach them.

**§13.3 memory enforcement policy** (in-task revision 2026-08-29,
`Settings.knowledge_parse_memory_enforcement`): this task's own macOS/
arm64 dev host proved the plan's "RLIMIT_AS works on macOS" premise
false — `setrlimit` refuses to lower RLIMIT_AS *or* RLIMIT_DATA to any
finite value here, even in a fresh minimal subprocess with both already
at `RLIM_INFINITY` (verified transcript in this group's report). Rather
than silently downgrading the security property everywhere, the CALLER
now passes an explicit `memory_enforcement: "rlimit" | "none"` — "rlimit"
(production default) installs RLIMIT_AS, falling back to RLIMIT_DATA,
and fails the parse `internal` if neither installs; "none" (refused by
`Settings` outside development|test, no exceptions) skips the memory
rlimit attempt entirely. RLIMIT_CPU and the wall-clock kill are ALWAYS
applied regardless of this policy — there is no way to disable those.
`probe_memory_enforcement()` lets a worker check, once at startup,
whether "rlimit" can actually install a ceiling on its host before it
ever claims a job."""
from __future__ import annotations

import multiprocessing
import time
from dataclasses import dataclass
from multiprocessing.connection import Connection

from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind

__all__ = ["ParseError", "parse_in_child", "probe_memory_enforcement"]

# Named `ParseError(kind=INTERNAL, detail=...)` codes (§13.3 memory
# enforcement policy, per the task lead's fix for a confound: without
# these, "no memory ceiling could be installed" and "the child crashed"
# both produced `ParseError(internal, 0)`, indistinguishable to a caller
# or a test). Never `0` for a real occurrence, so a caller can tell "no
# detail recorded" (legacy `0`) apart from a named cause.
DETAIL_NO_MEMORY_CEILING = 1
DETAIL_CHILD_CRASHED = 2
DETAIL_NO_VALUE = 3
DETAIL_STREAM_OVERRUN = 4

_MEMORY_ENFORCEMENT_VALUES = frozenset({"rlimit", "none"})

# Test-only synthetic MIME types (module docstring). Never in
# `parser_policy.ALLOWED_MIME_TYPES`; recognized ONLY by `_extract_text`
# below, purely to make resource-limit enforcement deterministically
# testable in-process.
TEST_MIME_INFINITE_LOOP = "application/x-test-infinite-loop"
TEST_MIME_ALLOCATE_PAST_LIMIT = "application/x-test-allocate-past-limit"
TEST_MIME_CRASH = "application/x-test-crash"
# Deterministically raises `MemoryError` from inside the extraction
# dispatch WITHOUT actually exhausting memory -- proves the `except
# MemoryError` -> `parse_limit_exceeded` mapping in an isolated real
# child (via `parse_in_child(..., memory_enforcement="none")`), never by
# calling `_child_entry` directly in the test process itself (that would
# apply `RLIMIT_CPU` to the TEST process, not a child -- a real incident
# during this group's development, fixed by adding this seam).
TEST_MIME_MEMORYERROR = "application/x-test-memoryerror"


@dataclass(frozen=True)
class ParseError:
    """§13.3: "a frozen dataclass carrying a failure kind and an integer
    detail — never a message string, never an exception object, never
    bytes". `kind` is one of `IngestionFailureKind`'s string constants;
    `detail` is a plain integer (a byte count, a page count, an exit
    code — never text)."""

    kind: str
    detail: int


def _extract_text(data: bytes, mime_type: str, *, max_pages: int, max_decompressed_bytes: int) -> str:
    """Runs INSIDE the child, after resource limits are set. Imports
    every parser library lazily, right here, so none of them is ever
    imported by the parent (or by any other module under
    `adapters/knowledge/`/`api/`) — the isolation invariant this module's
    docstring names."""
    if mime_type == TEST_MIME_INFINITE_LOOP:
        while True:
            time.sleep(0.01)
    if mime_type == TEST_MIME_ALLOCATE_PAST_LIMIT:
        chunks = []
        while True:
            chunks.append(bytearray(64 * 1024 * 1024))
    if mime_type == TEST_MIME_CRASH:
        import os

        os._exit(7)
    if mime_type == TEST_MIME_MEMORYERROR:
        raise MemoryError

    # Local imports: this function is the ONLY place these five parser
    # libraries are imported anywhere this module tree reaches from the
    # child (§13.7).
    from enterprise_support_agent.adapters.knowledge import parser_policy as policy

    if mime_type in (policy.MIME_PLAIN, policy.MIME_MARKDOWN, policy.MIME_CSV, policy.MIME_JSON):
        return policy.detect_and_decode(data, sample_bytes=4096)

    if mime_type == policy.MIME_HTML:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(data, "html.parser")
        return soup.get_text(separator="\n")

    if mime_type in (policy.MIME_XML, policy.MIME_XML_APP):
        from defusedxml.ElementTree import fromstring

        root = fromstring(data)
        return "\n".join(t.strip() for t in root.itertext() if t and t.strip())

    if mime_type == policy.MIME_PDF:
        import io

        from pypdf import PdfReader

        # Review fix (2026-08-29): encryption AND page-count both require
        # opening the PDF's cross-reference table -- a real parse of
        # hostile bytes that must happen HERE, in the isolated child,
        # never in parser_policy.py's parent-side check_policy. Both are
        # checked BEFORE extracting any page text.
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise _ChildParseFailure(IngestionFailureKind.CONTENT_ENCRYPTED, 0)
        if len(reader.pages) > max_pages:
            raise _ChildParseFailure(IngestionFailureKind.PARSE_LIMIT_EXCEEDED, len(reader.pages))
        return "\n".join(page.extract_text() or "" for page in reader.pages)

    if mime_type == policy.MIME_DOCX:
        import io

        from docx import Document

        document = Document(io.BytesIO(data))
        return "\n".join(paragraph.text for paragraph in document.paragraphs)

    if mime_type == policy.MIME_XLSX:
        import io

        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        lines: list[str] = []
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows(values_only=True):
                lines.append(" ".join(str(v) for v in row if v is not None))
        return "\n".join(lines)

    if mime_type == policy.MIME_ZIP:
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total = 0
            parts: list[str] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                total += info.file_size
                if total > max_decompressed_bytes:
                    raise _ChildParseFailure(IngestionFailureKind.PARSE_LIMIT_EXCEEDED, total)
                with zf.open(info) as member:
                    parts.append(policy.detect_and_decode(member.read(), sample_bytes=4096))
        return "\n".join(parts)

    raise _ChildParseFailure(IngestionFailureKind.UNSUPPORTED_MEDIA_TYPE, 0)


class _ChildParseFailure(Exception):
    """Internal-only: `_extract_text` raises this to hand `_child_entry`
    a typed `(kind, detail)` pair without constructing a `ParseError`
    (which would then have to be pickled back across the `Connection` —
    simpler to send the two plain values and rebuild `ParseError` in the
    parent, which already does that for every other outcome)."""

    def __init__(self, kind: str, detail: int) -> None:
        super().__init__()
        self.kind = kind
        self.detail = detail


def _install_memory_ceiling(mem_bytes: int) -> bool:
    """Tries `RLIMIT_AS`, falling back to `RLIMIT_DATA`, returning
    whether EITHER installed (§13.3 memory enforcement policy). Verified
    on this task's own macOS/arm64 dev host (Darwin 25.6.0): the kernel
    refuses to lower `RLIMIT_AS` — or `RLIMIT_DATA` — to any finite value,
    even in a fresh minimal subprocess with both already at
    `RLIM_INFINITY` (a platform fact, not a sizing problem; this group's
    report carries the verification transcript). `RLIMIT_DATA` is a real,
    honored fallback on platforms where the heap allocator counts against
    it (notably Linux, this worker's actual compose/production target) —
    tried second, never in place of `RLIMIT_AS` where that succeeds.
    Shared by `_child_entry` and `_probe_child_entry` so the probe tests
    the EXACT mechanism a real parse would use, not a re-implementation
    of it."""
    import resource

    for limit_kind in (resource.RLIMIT_AS, getattr(resource, "RLIMIT_DATA", None)):
        if limit_kind is None:
            continue
        try:
            resource.setrlimit(limit_kind, (mem_bytes, mem_bytes))
        except (ValueError, OSError):
            continue
        return True
    return False


def _child_entry(
    conn: Connection,
    data: bytes,
    mime_type: str,
    memory_mb: int,
    cpu_timeout_s: int,
    max_pages: int,
    max_decompressed_bytes: int,
    memory_enforcement: str,
) -> None:
    """The `multiprocessing.Process` target — module-level so the spawn
    context can pickle it by qualified name. Receives ONLY plain values
    (bytes, str, int) picked by `Process(args=...)`: no `BlobStore`, no
    `Settings`, no DSN, no repository. Sets resource limits BEFORE
    importing anything else (`_extract_text`'s own imports happen after
    this function has already called `setrlimit`).

    `memory_enforcement` (§13.3 memory enforcement policy): "rlimit"
    installs a memory ceiling via `_install_memory_ceiling` and fails
    closed if it cannot; "none" skips the memory ceiling attempt
    entirely — RLIMIT_CPU is ALWAYS installed and ALWAYS required
    regardless of this policy; there is no way to disable it."""
    import resource

    memory_ceiling_installed = memory_enforcement == "none" or _install_memory_ceiling(memory_mb * 1024 * 1024)

    cpu_ceiling_installed = False
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_timeout_s, cpu_timeout_s))
        cpu_ceiling_installed = True
    except (AttributeError, ValueError, OSError):
        pass

    if not (memory_ceiling_installed and cpu_ceiling_installed):
        # Fail closed (module docstring / ADR 0041 decision 2): if this
        # platform cannot enforce BOTH the required ceilings (a memory
        # ceiling by either mechanism above, UNLESS policy is "none", AND
        # a CPU ceiling, unconditionally), refuse to run unprotected
        # rather than parsing anyway.
        try:
            conn.send(("error", IngestionFailureKind.INTERNAL, DETAIL_NO_MEMORY_CEILING))
        finally:
            conn.close()
        return

    try:
        text = _extract_text(data, mime_type, max_pages=max_pages, max_decompressed_bytes=max_decompressed_bytes)
        conn.send(("ok", text))
    except _ChildParseFailure as failure:
        conn.send(("error", failure.kind, failure.detail))
    except MemoryError:
        conn.send(("error", IngestionFailureKind.PARSE_LIMIT_EXCEEDED, memory_mb))
    except Exception:
        # Never the exception's own text (§13.3: "never a message
        # string") — a recognized-but-unhandled failure inside
        # extraction is `internal`, same as a crash the parent detects
        # by exit code.
        conn.send(("error", IngestionFailureKind.INTERNAL, 0))
    finally:
        conn.close()


def _probe_child_entry(conn: Connection) -> None:
    """`probe_memory_enforcement`'s spawn target — module-level for the
    same pickling reason as `_child_entry`. Tries the EXACT mechanism
    `_child_entry` uses (`_install_memory_ceiling`) against a small,
    arbitrary probe size and reports back whether it installed."""
    conn.send(_install_memory_ceiling(64 * 1024 * 1024))
    conn.close()


def parse_in_child(
    data: bytes,
    mime_type: str,
    *,
    timeout_s: int,
    memory_mb: int,
    max_chars: int,
    max_pages: int,
    max_decompressed_bytes: int,
    memory_enforcement: str,
) -> str | ParseError:
    """§13.3, exactly, extended by the §13.3 memory enforcement policy
    (module docstring). Every keyword parameter above is REQUIRED with NO
    default (`tests/api/test_parser_sandbox.py::
    test_limits_are_required_keyword_parameters_with_no_defaults` pins
    this statically) — the caller always passes them from `Settings`.
    `memory_enforcement` must be `"rlimit"` or `"none"` (raises
    `ValueError` at call time otherwise, before any child is spawned).

    Spawns one child via `multiprocessing.get_context("spawn")` (never
    fork), joins with `timeout_s` wall-clock, and on expiry kills and
    reaps before returning — the same `finally` block reaps on every
    return path, including a child that raced past its own `RLIMIT_CPU`
    or crashed outright, so no orphan process is ever left behind."""
    if memory_enforcement not in _MEMORY_ENFORCEMENT_VALUES:
        raise ValueError(f"memory_enforcement must be 'rlimit' or 'none', got {memory_enforcement!r}")

    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    process = ctx.Process(
        target=_child_entry,
        args=(child_conn, data, mime_type, memory_mb, timeout_s, max_pages, max_decompressed_bytes, memory_enforcement),
    )
    process.start()
    child_conn.close()  # parent's copy of the child's write end
    try:
        process.join(timeout_s)
        if process.is_alive():
            process.kill()
            process.join()
            return ParseError(kind=IngestionFailureKind.PARSE_TIMEOUT, detail=timeout_s)

        try:
            outcome = parent_conn.recv() if parent_conn.poll() else None
        except EOFError:
            # The child's write end closed (process exit/crash) with no
            # value ever sent -- same "no value at all" case as below.
            outcome = None

        if outcome is None:
            # No value at all -- a crash, an unhandled fatal signal, or
            # an exit before `_child_entry` reached a `conn.send(...)`.
            # A nonzero exit code is a real crash; an exit code of 0 (or
            # unknown) with no value is the rarer "closed with nothing
            # sent" case -- distinct DETAIL_* codes so a caller (and the
            # crash test) can tell them apart from DETAIL_NO_MEMORY_CEILING.
            exitcode = process.exitcode
            detail = DETAIL_CHILD_CRASHED if exitcode else DETAIL_NO_VALUE
            return ParseError(kind=IngestionFailureKind.INTERNAL, detail=detail)

        if outcome[0] == "error":
            _, kind, detail = outcome
            return ParseError(kind=kind, detail=detail)

        _, text = outcome
        if len(text) > max_chars:
            return ParseError(kind=IngestionFailureKind.PARSE_LIMIT_EXCEEDED, detail=len(text))
        return text
    finally:
        parent_conn.close()
        if process.is_alive():
            process.kill()
        process.join()


def probe_memory_enforcement() -> bool:
    """One-shot startup probe (§13.3 memory enforcement policy): spawns a
    single trivial child (never fork — same isolation as a real parse)
    that tries `_install_memory_ceiling` and reports back whether it
    installed. A worker configured with `KNOWLEDGE_PARSE_MEMORY_ENFORCEMENT
    = rlimit` calls this ONCE at startup and refuses to start (fails
    closed at process start, not per job) if it returns `False` — group
    (d)'s wiring. Returns `False` on this task's own macOS/arm64 dev host
    (verified); a real Linux worker is expected to return `True`."""
    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_probe_child_entry, args=(child_conn,))
    process.start()
    child_conn.close()
    try:
        process.join(10)
        if process.is_alive():
            process.kill()
            process.join()
            return False
        try:
            result = parent_conn.recv() if parent_conn.poll() else False
        except EOFError:
            result = False
        return bool(result)
    finally:
        parent_conn.close()
        if process.is_alive():
            process.kill()
        process.join()
