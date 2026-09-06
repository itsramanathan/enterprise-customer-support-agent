"""Filename policy (TASK-0011, `docs/specs/phase2-contracts.md` §12.6).
The ONE place a caller-supplied filename becomes what is stored, listed,
and echoed back in a download header — a filename is never part of a
storage key (`ports/blob_store.py`'s `new_key`/`temp_key_for` mint keys
independently of it) and is never trusted into a filesystem path.

`normalise_filename`: NFC-normalise, strip the directory part (on both
`/` and `\\`), strip every control character (`< 0x20`, `0x7f`), collapse
whitespace, cap at `max_chars`, fall back to the documented placeholder
`"upload"` when the result is empty, then pass through
`adapters/knowledge/sanitizer.py::sanitize` — PII in a filename is PII
(§12.6's own closing sentence). Order matters: cap BEFORE sanitizing, per
§12.6's literal ordering, so a sanitizer substitution (e.g.
`[REDACTED_EMAIL]`) can legitimately push the final string a little past
`max_chars` — the cap bounds the caller-controlled input, not the
sanitizer's own placeholder text.

`content_disposition_attachment`: the ONE header-builder for
`Content-Disposition: attachment; ...` (§12.5) — an ASCII fallback
(non-ASCII -> `_`, `"`/`\\` escaped, no control character can survive,
since `normalise_filename` already stripped them and this function
defensively strips any that slip through) plus `filename*=UTF-8''<RFC
5987 percent-encoded>` for every input, including an empty string.
"""
from __future__ import annotations

import unicodedata
import urllib.parse

from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize

__all__ = ["normalise_filename", "content_disposition_attachment"]

_PLACEHOLDER = "upload"


def _is_control(ch: str) -> bool:
    code = ord(ch)
    return code < 0x20 or code == 0x7F


def normalise_filename(raw: str | None, *, max_chars: int) -> str:
    """§12.6, exactly: NFC-normalise; strip the directory part on both
    separators; strip control characters; collapse whitespace; cap at
    `max_chars` (must be positive — `Settings.knowledge_filename_max_chars`
    fails closed on anything else); empty -> the placeholder; then
    `sanitize()`."""
    value = raw or ""
    value = unicodedata.normalize("NFC", value)
    # Strip any directory component the caller sent, on EITHER separator
    # — never trust a caller's filename to be a bare name.
    value = value.replace("\\", "/").rsplit("/", 1)[-1]
    value = "".join(ch for ch in value if not _is_control(ch))
    value = " ".join(value.split())  # collapse all whitespace runs to single spaces, strip ends
    value = value[:max_chars]
    if not value:
        value = _PLACEHOLDER
    return sanitize(value)


def _ascii_fallback(file_name: str) -> str:
    """A `quoted-string`-safe ASCII rendering: non-ASCII -> `_`; `"` and
    `\\` escaped so the surrounding quotes in the header stay well-formed;
    any control character (CR/LF included) is dropped rather than
    escaped — `normalise_filename` never lets one through, but this
    function must still be safe standalone against an arbitrary input."""
    pieces: list[str] = []
    for ch in file_name:
        if _is_control(ch):
            continue
        if ch in ('"', "\\"):
            pieces.append("\\" + ch)
        elif ord(ch) > 0x7E:
            pieces.append("_")
        else:
            pieces.append(ch)
    result = "".join(pieces)
    return result or _PLACEHOLDER


def content_disposition_attachment(file_name: str) -> str:
    """§12.5's header value, for every input: `attachment;
    filename="<ascii fallback>"; filename*=UTF-8''<RFC 5987 percent-
    encoded file_name>`. `quote(..., safe="")` percent-encodes everything
    outside RFC 5987's unreserved set (including `/`), which is what a
    filename containing either separator — impossible after
    `normalise_filename`, but this function is a standalone builder too —
    needs encoded rather than left to be misread as a path."""
    ascii_fallback = _ascii_fallback(file_name)
    encoded = urllib.parse.quote(file_name, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
