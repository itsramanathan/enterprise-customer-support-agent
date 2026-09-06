"""RED-first tests for `adapters/knowledge/sanitizer.py` (TASK-0004 c1-1,
`docs/specs/phase2-contracts.md` §1 "Sanitize before persist"). This is the
single PII seam every persistence path must pass through — see
`tests/invariants/test_knowledge_pii_persistence_boundary.py` for the
static proof that every version-row INSERT calls this module, and
`tests/api/test_knowledge_pii_boundary.py` for the live-Postgres proof
that seeded PII never reaches disk.

Deterministic: same input always produces the same output (no
timestamps, no randomness) — `content_sha256` (§1) is computed over the
sanitized text, so a nondeterministic scrubber would make the hash
nondeterministic too.
"""
from __future__ import annotations

from enterprise_support_agent.adapters.knowledge.sanitizer import sanitize


def test_redacts_email_address() -> None:
    out = sanitize("contact jane.doe+work@example.com for details")
    assert "jane.doe+work@example.com" not in out
    assert "[REDACTED_EMAIL]" in out


def test_redacts_e164_phone_number() -> None:
    out = sanitize("call +14155552671 now")
    assert "+14155552671" not in out
    assert "[REDACTED_PHONE]" in out


def test_redacts_us_phone_number_with_separators() -> None:
    out = sanitize("call (415) 555-2671 now")
    assert "555-2671" not in out
    assert "[REDACTED_PHONE]" in out


def test_redacts_dashed_us_phone_number() -> None:
    out = sanitize("reach me at 415-555-2671 please")
    assert "415-555-2671" not in out
    assert "[REDACTED_PHONE]" in out


def test_redacts_16_digit_card_number_spaced() -> None:
    out = sanitize("card 4111 1111 1111 1111 on file")
    assert "4111 1111 1111 1111" not in out
    assert "[REDACTED_CARD]" in out


def test_redacts_16_digit_card_number_dashed() -> None:
    out = sanitize("card 4111-1111-1111-1111 on file")
    assert "4111-1111-1111-1111" not in out
    assert "[REDACTED_CARD]" in out


def test_redacts_16_digit_card_number_contiguous() -> None:
    out = sanitize("card 4111111111111111 on file")
    assert "4111111111111111" not in out
    assert "[REDACTED_CARD]" in out


def test_redacts_ssn_shaped_value() -> None:
    out = sanitize("ssn 512-33-9871 on file")
    assert "512-33-9871" not in out
    assert "[REDACTED_SSN]" in out


def test_deterministic_same_input_same_output() -> None:
    text = "email a@b.com, phone 415-555-2671, ssn 512-33-9871"
    assert sanitize(text) == sanitize(text)


def test_no_false_positive_on_uuid() -> None:
    out = sanitize("id 550e8400-e29b-41d4-a716-446655440000 was created")
    assert out == "id 550e8400-e29b-41d4-a716-446655440000 was created"


def test_no_false_positive_on_version_string() -> None:
    out = sanitize("upgraded to 192.168.1.10 and app v2.3.401.7")
    assert out == "upgraded to 192.168.1.10 and app v2.3.401.7"


def test_leaves_unrelated_text_untouched() -> None:
    out = sanitize("The quarterly report covers Q3 revenue growth of 12%.")
    assert out == "The quarterly report covers Q3 revenue growth of 12%."


def test_redacts_multiple_pii_items_in_one_text() -> None:
    out = sanitize("Reach Jane at jane@example.com or 415-555-2671, ssn 512-33-9871.")
    assert "jane@example.com" not in out
    assert "415-555-2671" not in out
    assert "512-33-9871" not in out
    assert out.count("[REDACTED_EMAIL]") == 1
    assert out.count("[REDACTED_PHONE]") == 1
    assert out.count("[REDACTED_SSN]") == 1
