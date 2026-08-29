"""TASK-0011 (`docs/specs/phase2-contracts.md` §12.6): `adapters/
knowledge/filenames.py`'s two pure functions."""
from __future__ import annotations

from enterprise_support_agent.adapters.knowledge.filenames import (
    content_disposition_attachment,
    normalise_filename,
)


def test_normalise_filename_nfc_strips_controls_and_paths_caps_length_and_sanitizes_pii() -> None:
    # NFC normalisation: a combining-character decomposed form collapses
    # to its precomposed equivalent.
    decomposed = "cafe\u0301.txt"  # "café.txt", e + combining acute accent
    assert normalise_filename(decomposed, max_chars=200) == "café.txt"

    # Directory components stripped on BOTH separators.
    assert normalise_filename("../../etc/passwd", max_chars=200) == "passwd"
    assert normalise_filename(r"C:\Users\bob\secret.docx", max_chars=200) == "secret.docx"

    # Control characters stripped; whitespace collapsed.
    assert normalise_filename("re\x00port\x7f  final.pdf", max_chars=200) == "report final.pdf"

    # Cap at max_chars (applied BEFORE the sanitizer per §12.6's ordering).
    long_name = "a" * 300 + ".txt"
    result = normalise_filename(long_name, max_chars=10)
    assert len(result) == 10

    # Empty / None / all-control -> the documented placeholder.
    assert normalise_filename("", max_chars=200) == "upload"
    assert normalise_filename(None, max_chars=200) == "upload"
    assert normalise_filename("\x00\x01\x02", max_chars=200) == "upload"

    # PII in a filename is redacted the same way sanitizer.sanitize()
    # redacts anywhere else (the email pattern's greedy domain/TLD match
    # consumes the whole "bob@example.com.txt" run here, same as it would
    # for that string appearing in any other sanitized field).
    assert normalise_filename("bob@example.com.txt", max_chars=200) == "[REDACTED_EMAIL]"
    assert normalise_filename("contact bob@example.com please.pdf", max_chars=200) == (
        "contact [REDACTED_EMAIL] please.pdf"
    )


def test_content_disposition_encodes_every_input_safely() -> None:
    # Plain ASCII filename: no percent-encoding surprises, ascii fallback
    # matches the UTF-8 name exactly.
    header = content_disposition_attachment("report.txt")
    assert header == "attachment; filename=\"report.txt\"; filename*=UTF-8''report.txt"

    # Embedded double quote and backslash are escaped in the ASCII
    # fallback (they sit inside a quoted-string).
    header = content_disposition_attachment('weird"name\\file.txt')
    assert '\\"' in header
    assert "\\\\" in header

    # CR/LF cannot survive into the header at all (header-injection
    # defense-in-depth, even though normalise_filename already strips
    # these before this function ever sees them).
    header = content_disposition_attachment("evil\r\nSet-Cookie: x=1")
    assert "\r" not in header
    assert "\n" not in header

    # Non-ASCII: ascii fallback substitutes '_', the RFC 5987 extended
    # value carries the real UTF-8 bytes, percent-encoded.
    header = content_disposition_attachment("caf\u00e9.txt")
    assert 'filename="caf_.txt"' in header
    assert "filename*=UTF-8''caf%C3%A9.txt" in header

    # Empty filename still produces a well-formed header with the
    # documented placeholder in the ASCII fallback slot.
    header = content_disposition_attachment("")
    assert 'filename="upload"' in header
    assert "filename*=UTF-8''" in header
