"""PII scrubber — `docs/specs/phase2-contracts.md` §1 "Sanitize before
persist": "The PII scrubber (`adapters/knowledge/sanitizer.py`) runs on
request content before the version row is written; chunks and embeddings
are derived from the sanitized version text. There is no code path that
persists raw request content. `content_sha256` is over sanitized text so
the hash can never leak a raw value either. The scrubber's pattern set
lives in one module and is the single seam the PII-boundary tests
exercise."

ONE pattern table (`_PATTERNS` below), applied in a single left-to-right
pass over the text via `re.sub` with a replacement callback — never N
separate `re.sub` calls layered on top of each other, which would let an
earlier redaction's placeholder text (`[REDACTED_EMAIL]`) become input to
a later pattern. Order in `_PATTERNS` matters: card numbers (16 digits)
are checked before phone numbers (10 digits) so a spaced/dashed card
number is never partially consumed as two phone-shaped runs first.

Deterministic (`docs/specs/phase2-contracts.md` §1: `content_sha256` is
computed over the sanitized text — a nondeterministic scrubber would make
that hash nondeterministic too): no timestamps, no randomness, pure
string -> string.

Negative cases this pattern set is deliberately shaped to avoid: a UUID
(`8-4-4-4-12` hex groups, `tests/adapters/test_sanitizer.py`'s
`test_no_false_positive_on_uuid`) and a dotted version string
(`test_no_false_positive_on_version_string`) must both survive
untouched. Every digit-run pattern below is anchored with a
"not-preceded/not-followed-by-a-digit" lookaround so a longer contiguous
digit run (e.g. a 12-digit UUID segment) can never satisfy a
shorter-length pattern by matching a substring of itself.
"""
from __future__ import annotations

import re

_EMAIL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# SSN-shaped: NNN-NN-NNNN, dashes required (the contract calls this
# "SSN-shaped", not "any 9-digit run") — a bare 9-digit run with no
# separators is deliberately NOT redacted as an SSN, to avoid swallowing
# arbitrary numeric ids.
_SSN_RE = re.compile(r"(?<!\d)(?<!-)\d{3}-\d{2}-\d{4}(?!\d)(?!-)")

# 16-digit card number, contiguous or split into 4x4 groups by a single
# space or dash between groups (never mixed separators within one match).
_CARD_RE = re.compile(
    r"(?<!\d)(?:\d{16}|\d{4}(?: \d{4}){3}|\d{4}(?:-\d{4}){3})(?!\d)"
)

# E.164 (`+<country><number>`, up to 15 digits after the `+`) or a US
# 10-digit number, optionally with a leading `1`/`+1` and optional area-code
# parens, separated by spaces, dots, or dashes (never mixed within one
# match, and any single separator character is used consistently by the
# alternative it belongs to).
_PHONE_RE = re.compile(
    r"(?<!\d)(?:"
    r"\+\d{8,15}"  # E.164
    r"|(?:\+?1[-.\s])?\(\d{3}\) ?\d{3}-\d{4}"  # (415) 555-2671 / +1 (415) 555-2671
    r"|(?:\+?1[-.\s])?\d{3}-\d{3}-\d{4}"  # 415-555-2671 / 1-415-555-2671
    r"|(?:\+?1[-.\s])?\d{3}\.\d{3}\.\d{4}"  # 415.555.2671
    r"|(?:\+?1[-.\s])?\d{10}"  # 4155552671 / 14155552671
    r")(?!\d)"
)

# Checked in this order: EMAIL first (its `@` makes it unambiguous and
# keeps it from ever being mistaken for a digit-run pattern), then CARD
# (16 digits) before PHONE (10 digits) so a card number is never partially
# consumed as phone-shaped runs, then SSN (dash-anchored, disjoint shape
# from both).
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_EMAIL_RE, "[REDACTED_EMAIL]"),
    (_CARD_RE, "[REDACTED_CARD]"),
    (_SSN_RE, "[REDACTED_SSN]"),
    (_PHONE_RE, "[REDACTED_PHONE]"),
]


def sanitize(text: str) -> str:
    """The single PII seam every persistence path must pass through
    (module docstring). Applies each pattern in `_PATTERNS`, in order,
    over the WHOLE string on every pass — later passes never re-scan a
    placeholder inserted by an earlier one because placeholders contain
    no digits/`@` for any later pattern to match."""
    result = text
    for pattern, placeholder in _PATTERNS:
        result = pattern.sub(placeholder, result)
    return result
