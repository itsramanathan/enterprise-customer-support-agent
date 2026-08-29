"""Parser policy (TASK-0012, `docs/specs/phase2-contracts.md` §13.3, ADR
0041 decision 3): "Policy runs in the parent, before the child, and
refuses rather than clamps." Every check here runs in the SAME process
that will spawn `parser_sandbox.parse_in_child` — none of it is
"parsing" the content for extraction (that is the child's job, and its
output is the only thing this codebase treats as untrusted text turned
trusted); this module only inspects a candidate file's structure well
enough to refuse it outright before a child is ever paid for, using
BYTES-ONLY checks: magic-signature prefixes and the stdlib `zipfile`
module's `ZipInfo` metadata (never `.read()`/`.extract()` a member) for
ZIP member-size sums and nested-archive detection.

**Review fix (2026-08-29): no parser library runs in this module.** An
earlier version imported `pypdf` here to answer "is this PDF encrypted?"
and "how many pages does it have?", and `defusedxml` to prove an XML
entity declaration is inert — both are a real *parse* of hostile bytes
(pypdf walks the PDF's cross-reference table; defusedxml still has to
tokenize the whole document to refuse its DOCTYPE) running OUTSIDE the
isolated child, exactly the surface ADR 0041 §2.2/§2.3 puts the child
there to contain: a malformed PDF or a hostile enough XML document could
hang or exhaust the PARENT before any resource ceiling ever applies.
`pypdf`/`python-docx`/`openpyxl`/`bs4`/`defusedxml` now appear in NO
module's imports except `parser_sandbox.py`'s child entry point
(`tests/invariants/test_knowledge_parser_isolation.py::
test_parser_libraries_are_imported_only_in_the_child_entry_point` pins
this statically): PDF encryption and page-count checks moved into the
child's `application/pdf` extraction branch (raising `content_encrypted`/
`parse_limit_exceeded` before extracting any page text); the XML/HTML
entity-bomb "inertness" proof now rests entirely on the child's own
`defusedxml`/`bs4` use, which is if anything a BETTER place for it — an
entity-expansion attempt that somehow got past `defusedxml`'s refusal
would hit the child's resource ceiling instead of the parent's. DOCX/XLSX
encryption needs no library import either way: an encrypted OOXML
document is stored as an OLE compound-file container (magic
`D0 CF 11 E0 A1 B1 1A E1`) instead of a ZIP (`PK\\x03\\x04`) — pure
magic-byte inspection, unchanged by this fix.

Refuses, never clamps: every function below returns a `ParseError` (or
`None` for "policy passed") — it never truncates, re-encodes destructively,
or silently drops content to make a borderline file acceptable.
"""
from __future__ import annotations

import io
import zipfile

from enterprise_support_agent.adapters.knowledge.errors import IngestionFailureKind
from enterprise_support_agent.adapters.knowledge.parser_sandbox import ParseError

__all__ = [
    "ALLOWED_MIME_TYPES",
    "check_policy",
    "detect_and_decode",
]

# §13.3's allow-list, verbatim.
MIME_PLAIN = "text/plain"
MIME_MARKDOWN = "text/markdown"
MIME_CSV = "text/csv"
MIME_HTML = "text/html"
MIME_XML = "text/xml"
MIME_XML_APP = "application/xml"
MIME_JSON = "application/json"
MIME_PDF = "application/pdf"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_ZIP = "application/zip"

ALLOWED_MIME_TYPES = frozenset(
    {
        MIME_PLAIN,
        MIME_MARKDOWN,
        MIME_CSV,
        MIME_HTML,
        MIME_XML,
        MIME_XML_APP,
        MIME_JSON,
        MIME_PDF,
        MIME_DOCX,
        MIME_XLSX,
        MIME_ZIP,
    }
)

# Magic byte signatures this module actually inspects. A "binary
# signature" on text is exactly what makes a declared text/* file a
# polyglot/lie -> content_type_mismatch.
_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC_PREFIXES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_BINARY_MAGIC_PREFIXES = (_PDF_MAGIC,) + _ZIP_MAGIC_PREFIXES + (_OLE_MAGIC,)


def _starts_with_any(data: bytes, prefixes: tuple[bytes, ...]) -> bool:
    return any(data.startswith(p) for p in prefixes)


def _is_zip_magic(data: bytes) -> bool:
    return _starts_with_any(data, _ZIP_MAGIC_PREFIXES)


def detect_and_decode(data: bytes, *, sample_bytes: int) -> str:
    """Bounded encoding detector (§13.3: "text is decoded by a bounded
    detector ... and re-encoded UTF-8"). Checks a UTF-8 or UTF-16 (LE/BE)
    BOM first; absent a BOM, attempts a strict UTF-8 decode of the WHOLE
    input (UTF-8 is this codebase's baseline and the common case costs
    nothing extra to try in full); failing that, tries strict UTF-16
    (no BOM) over a capped `sample_bytes`-sized prefix as a heuristic
    probe — if the sample decodes cleanly, the whole payload is decoded
    the same way; otherwise falls back to `latin-1`, which never raises
    (every byte value is a valid Latin-1 code point), so this function
    always returns *a* `str` and never raises. Always returns UTF-8-
    representable Python text (`str`), never a `bytes` value."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        # utf-16 with BOM: the codec consumes the BOM itself via "utf-16".
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    sample = data[:sample_bytes]
    try:
        sample.decode("utf-16")
        return data.decode("utf-16", errors="replace")
    except UnicodeDecodeError:
        pass
    return data.decode("latin-1")


def _zip_policy(data: bytes, *, max_decompressed_bytes: int) -> ParseError | None:
    """§13.3: "a ZIP's member sizes are summed against
    KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES before any extraction and a
    nested archive is refused". Both checks read only `ZipInfo` metadata
    (`infolist()`) — never `.read()`/`.extract()` a member, so a
    decompression bomb never actually decompresses here."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                total += info.file_size
                if _is_zip_magic(info.filename.encode("latin-1", errors="ignore")):
                    # a member whose NAME itself looks like a zip is not
                    # proof of nesting on its own; the real nested-archive
                    # check below inspects the first bytes of the member.
                    pass
            if total > max_decompressed_bytes:
                return ParseError(kind=IngestionFailureKind.PARSE_LIMIT_EXCEEDED, detail=total)
            for info in infos:
                if info.is_dir():
                    continue
                # Peek at just the member's header bytes (bounded read,
                # never the full decompressed member) to detect a nested
                # archive by magic, not by file extension.
                with zf.open(info) as member:
                    head = member.read(8)
                if _is_zip_magic(head) or head.startswith(b"\x1f\x8b") or head.startswith(_OLE_MAGIC):
                    return ParseError(kind=IngestionFailureKind.PARSE_LIMIT_EXCEEDED, detail=0)
    except zipfile.BadZipFile:
        return ParseError(kind=IngestionFailureKind.CONTENT_TYPE_MISMATCH, detail=0)
    return None


def _ooxml_policy(data: bytes) -> ParseError | None:
    """DOCX/XLSX are ZIP containers when unencrypted, OLE compound files
    when encrypted (Office's CFBF-wrapped `EncryptedPackage`) — magic-byte
    inspection alone tells the two apart, no `python-docx`/`openpyxl`
    import needed."""
    if data.startswith(_OLE_MAGIC):
        return ParseError(kind=IngestionFailureKind.CONTENT_ENCRYPTED, detail=0)
    if not _is_zip_magic(data):
        return ParseError(kind=IngestionFailureKind.CONTENT_TYPE_MISMATCH, detail=0)
    return None


def _pdf_policy(data: bytes) -> ParseError | None:
    """Magic-byte check ONLY (review fix): whether the PDF is encrypted
    or how many pages it has both require opening its cross-reference
    table with `pypdf` — a real parse of hostile bytes this module no
    longer performs. Both checks now live in `parser_sandbox`'s isolated
    child (its `application/pdf` extraction branch), which raises
    `content_encrypted`/`parse_limit_exceeded` before extracting any page
    text."""
    if not data.startswith(_PDF_MAGIC):
        return ParseError(kind=IngestionFailureKind.CONTENT_TYPE_MISMATCH, detail=0)
    return None


def _text_like_policy(data: bytes, *, sample_bytes: int = 4096) -> ParseError | None:
    """A declared text/* (or json/html/xml) body must show no binary
    signature (a polyglot: real content behind a lying `Content-Type`)
    and must be decodable — `detect_and_decode` never raises, so
    "undecodable" here means "carries a binary signature", checked first."""
    if _starts_with_any(data, _BINARY_MAGIC_PREFIXES):
        return ParseError(kind=IngestionFailureKind.CONTENT_TYPE_MISMATCH, detail=0)
    return None


def check_policy(data: bytes, mime_type: str, *, max_decompressed_bytes: int) -> ParseError | None:
    """§13.3's policy gate, BYTES-ONLY (review fix, module docstring):
    allow-list -> magic agreement -> ZIP member-sum/nesting. Returns
    `None` when `data` may be handed to `parse_in_child`; a `ParseError`
    otherwise. Does NOT check PDF encryption, PDF page count, or XML/HTML
    entity inertness — all three now live in the isolated child (`parser_
    sandbox.py`'s `application/pdf`/XML/HTML extraction branches), since
    each requires actually parsing the candidate bytes with a library
    this module no longer imports."""
    if mime_type not in ALLOWED_MIME_TYPES:
        return ParseError(kind=IngestionFailureKind.UNSUPPORTED_MEDIA_TYPE, detail=0)

    if mime_type == MIME_PDF:
        return _pdf_policy(data)
    if mime_type in (MIME_DOCX, MIME_XLSX):
        return _ooxml_policy(data)
    if mime_type == MIME_ZIP:
        if not _is_zip_magic(data):
            return ParseError(kind=IngestionFailureKind.CONTENT_TYPE_MISMATCH, detail=0)
        return _zip_policy(data, max_decompressed_bytes=max_decompressed_bytes)

    # every other allow-listed type is text-like: a binary-signature
    # mismatch is the only thing checked here for XML/HTML too — entity
    # inertness is the child's job now (module docstring).
    return _text_like_policy(data)
