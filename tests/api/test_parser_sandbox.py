"""TASK-0012 group (c) (`docs/specs/phase2-contracts.md` §13.3, ADR 0041
decision 2; §13.3 memory enforcement policy, in-task revision
2026-08-29): `parser_sandbox.parse_in_child` — one child per call, from a
`multiprocessing.get_context("spawn")` context, with `RLIMIT_CPU` always
applied and a memory ceiling applied per the caller's
`memory_enforcement` policy, before any parser library import.

The timeout/memory/crash tests below drive `parse_in_child` with the
module's test-only synthetic MIME types (`TEST_MIME_*`) rather than a
crafted malicious file — the same "injectable seam" shape
`adapters/knowledge/errors.py`'s `IngestionFailureInjected` already uses
elsewhere in this codebase, chosen because a real file's timing/memory
behaviour is not reliably reproducible across machines, while these
synthetic types are deterministic and are never in
`parser_policy.ALLOWED_MIME_TYPES` (so a real train job can never reach
them).

Every `parse_in_child` call below passes `memory_enforcement="none"`
EXCEPT the one test that specifically targets real OS-level memory-rlimit
enforcement (`test_a_child_allocating_past_the_limit_yields_parse_limit_exceeded`,
infra-gated by a real `probe_memory_enforcement()` call — this task's own
macOS/arm64 dev host cannot install RLIMIT_AS/RLIMIT_DATA at all, so it
skips there and RUNS on Linux, the compose/CI target). The probe test
itself measures that host fact independently rather than pinning either
platform's answer as a constant. RLIMIT_CPU and
the wall-clock kill are unaffected by `memory_enforcement` and are
exercised by every test here regardless."""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind
from enterprise_support_agent.adapters.knowledge.parser_sandbox import (
    DETAIL_CHILD_CRASHED,
    DETAIL_NO_MEMORY_CEILING,
    TEST_MIME_ALLOCATE_PAST_LIMIT,
    TEST_MIME_CRASH,
    TEST_MIME_INFINITE_LOOP,
    TEST_MIME_MEMORYERROR,
    ParseError,
    parse_in_child,
    probe_memory_enforcement,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "files"


def _has_psutil() -> bool:
    try:
        import psutil  # noqa: F401

        return True
    except ImportError:
        return False


def test_a_looping_child_is_killed_at_the_wall_clock_and_yields_parse_timeout_with_no_orphan() -> None:
    started = time.monotonic()
    result = parse_in_child(
        b"",
        TEST_MIME_INFINITE_LOOP,
        timeout_s=1,
        memory_mb=256,
        max_chars=1000,
        max_pages=10,
        max_decompressed_bytes=1_000_000,
        memory_enforcement="none",
    )
    elapsed = time.monotonic() - started

    assert isinstance(result, ParseError)
    assert result.kind == IngestionFailureKind.PARSE_TIMEOUT
    # Killed at (approximately) the wall clock, not left to run away.
    assert elapsed < 5.0

    # No orphan: nothing calling itself a child of THIS process remains
    # (other than multiprocessing's own long-lived `resource_tracker`,
    # which spawn leaves running as a housekeeping process after first
    # use and is not the parse child itself).
    if _has_psutil():
        import psutil

        children = psutil.Process(os.getpid()).children(recursive=True)
        leftover = [c for c in children if "resource_tracker" not in " ".join(c.cmdline())]
        assert leftover == [], f"orphaned child process(es) after timeout: {leftover}"


_INDEPENDENT_RLIMIT_TRIAL = """
import resource, sys
installed = False
for name in ("RLIMIT_AS", "RLIMIT_DATA"):
    kind = getattr(resource, name, None)
    if kind is None:
        continue
    try:
        resource.setrlimit(kind, (64 * 1024 * 1024, 64 * 1024 * 1024))
    except (ValueError, OSError):
        continue
    installed = True
    break
sys.stdout.write("1" if installed else "0")
"""


def _host_can_install_a_memory_rlimit() -> bool:
    """Independent measurement of the fact `probe_memory_enforcement` is
    supposed to report: a FRESH plain interpreter (`subprocess`, not
    `multiprocessing`; not `_install_memory_ceiling`) tries to lower
    RLIMIT_AS, then RLIMIT_DATA, to 64 MiB. Runs in a child on purpose --
    a successful `setrlimit` in the test process itself would cap the
    whole pytest run."""
    completed = subprocess.run(
        [sys.executable, "-c", _INDEPENDENT_RLIMIT_TRIAL],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert completed.stdout in {"0", "1"}, completed.stdout
    return completed.stdout == "1"


def test_probe_memory_enforcement_reports_whether_a_ceiling_can_be_installed() -> None:
    """Real (not mocked) probe of this exact host, compared against an
    INDEPENDENT trial of the same OS fact -- never against a constant.
    An earlier version pinned `is False`, which was true only of this
    repo's Darwin/arm64 dev host (its kernel refuses to lower RLIMIT_AS
    or RLIMIT_DATA to any finite value) and red on every Linux runner,
    where the rlimit installs and the probe correctly answers True. The
    probe's contract is "tell the truth about THIS host", so the
    expectation is measured here, per host, by a different mechanism."""
    expected = _host_can_install_a_memory_rlimit()
    assert probe_memory_enforcement() is expected


def test_a_child_allocating_past_the_limit_yields_parse_limit_exceeded() -> None:
    if not probe_memory_enforcement():
        pytest.skip(
            "SKIPPED-BLOCKING: this host cannot install a memory rlimit "
            "(RLIMIT_AS/RLIMIT_DATA both refuse any finite value on macOS/arm64) "
            "-- real enforcement is verified on the Linux/compose worker target."
        )
    result = parse_in_child(
        b"",
        TEST_MIME_ALLOCATE_PAST_LIMIT,
        timeout_s=10,
        memory_mb=64,
        max_chars=1000,
        max_pages=10,
        max_decompressed_bytes=1_000_000,
        memory_enforcement="rlimit",
    )
    assert isinstance(result, ParseError)
    assert result.kind == IngestionFailureKind.PARSE_LIMIT_EXCEEDED


def test_a_memory_error_during_extraction_maps_to_parse_limit_exceeded() -> None:
    """Ungated unit-level proof of the MemoryError -> parse_limit_exceeded
    MAPPING itself (`_child_entry`'s `except MemoryError` clause), honest
    about testing the mapping rather than real OS enforcement:
    `TEST_MIME_MEMORYERROR` raises `MemoryError` deterministically from
    inside a REAL isolated child (via `parse_in_child`, `memory_enforcement
    ="none"` so no rlimit install is needed) -- never by calling
    `_child_entry` directly in the test process itself. (An earlier
    version of this test did exactly that with a monkeypatched
    `_extract_text`, which applies `RLIMIT_CPU` to the TEST process
    itself and killed the whole suite with SIGXCPU partway through a
    later, unrelated test -- fixed by adding this synthetic MIME seam
    instead.)"""
    result = parse_in_child(
        b"",
        TEST_MIME_MEMORYERROR,
        timeout_s=10,
        memory_mb=256,
        max_chars=1000,
        max_pages=10,
        max_decompressed_bytes=1_000_000,
        memory_enforcement="none",
    )
    assert isinstance(result, ParseError)
    assert result.kind == IngestionFailureKind.PARSE_LIMIT_EXCEEDED
    assert result.detail == 256


def test_a_crashing_child_yields_internal_and_parse_error_carries_no_message_string() -> None:
    result = parse_in_child(
        b"",
        TEST_MIME_CRASH,
        timeout_s=10,
        memory_mb=256,
        max_chars=1000,
        max_pages=10,
        max_decompressed_bytes=1_000_000,
        memory_enforcement="none",
    )
    assert isinstance(result, ParseError)
    assert result.kind == IngestionFailureKind.INTERNAL
    # A real crash (os._exit before any conn.send) is DETAIL_CHILD_CRASHED
    # -- distinct from DETAIL_NO_MEMORY_CEILING (fail-closed) so the two
    # causes are never confounded behind an identical detail=0.
    assert result.detail == DETAIL_CHILD_CRASHED
    assert result.detail != DETAIL_NO_MEMORY_CEILING
    # `ParseError` carries only `kind` (a closed-set tag) and `detail`
    # (a plain int) -- there is structurally no field a message string
    # could occupy.
    field_types = {f: type(getattr(result, f)) for f in ("kind", "detail")}
    assert field_types == {"kind": str, "detail": int}


def test_output_over_max_chars_is_parse_limit_exceeded() -> None:
    data = (FIXTURES / "plain.txt").read_bytes()
    result = parse_in_child(
        data,
        "text/plain",
        timeout_s=10,
        memory_mb=256,
        max_chars=5,  # the fixture decodes to far more than 5 chars
        max_pages=10,
        max_decompressed_bytes=1_000_000,
        memory_enforcement="none",
    )
    assert isinstance(result, ParseError)
    assert result.kind == IngestionFailureKind.PARSE_LIMIT_EXCEEDED


def test_limits_are_required_keyword_parameters_with_no_defaults() -> None:
    sig = inspect.signature(parse_in_child)
    kwonly = [p for p in sig.parameters.values() if p.kind is inspect.Parameter.KEYWORD_ONLY]
    names = {p.name for p in kwonly}
    assert names == {
        "timeout_s",
        "memory_mb",
        "max_chars",
        "max_pages",
        "max_decompressed_bytes",
        "memory_enforcement",
    }
    for param in kwonly:
        assert param.default is inspect.Parameter.empty, f"{param.name} must have NO default"


def test_memory_enforcement_rejects_an_unknown_value_before_spawning_a_child() -> None:
    with pytest.raises(ValueError, match="memory_enforcement"):
        parse_in_child(
            b"",
            "text/plain",
            timeout_s=10,
            memory_mb=256,
            max_chars=1000,
            max_pages=10,
            max_decompressed_bytes=1_000_000,
            memory_enforcement="best-effort",
        )


def test_child_uses_spawn_and_imports_no_settings_blobstore_or_asyncpg() -> None:
    import ast

    from enterprise_support_agent.adapters.knowledge import parser_sandbox as sandbox_module

    assert sandbox_module.__file__ is not None
    module_path = Path(sandbox_module.__file__)
    source = module_path.read_text(encoding="utf-8")
    assert 'get_context("spawn")' in source, "parse_in_child must spawn, never fork"

    tree = ast.parse(source, filename=str(module_path))
    forbidden_names = {"asyncpg", "Settings", "BlobStore"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
                imported.add(alias.asname or alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported.add(alias.asname or alias.name)
            if node.module:
                imported.add(node.module.split(".")[0])
    violations = forbidden_names & imported
    assert not violations, f"parser_sandbox.py must not import {violations}"


def test_a_child_processing_a_real_pdf_extracts_its_text() -> None:
    """Non-vacuity for the extraction dispatch itself, not just the
    synthetic seams above."""
    data = (FIXTURES / "tiny.pdf").read_bytes()
    result = parse_in_child(
        data,
        "application/pdf",
        timeout_s=10,
        memory_mb=256,
        max_chars=10_000,
        max_pages=10,
        max_decompressed_bytes=1_000_000,
        memory_enforcement="none",
    )
    assert isinstance(result, str)
    assert "Hello, world!" in result
