"""RED-first tests for `knowledge/url/canonical.py` (TASK-0014.2,
`docs/specs/phase2-contracts.md` §14.5/§14.6, ADR 0040). This table is
built from §14.6's eight canonicalisation rules and §14.5's admission
rules BEFORE the module was written (EXP-0008) — every expected value
below is a value derived from reading the contract prose, not from
running the code.

Node ids are pinned verbatim in `TASK-0014.overview.md` §4 / the risk
ledger's `evidence[].proof` — do not rename these four tests.
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.knowledge.url.canonical import (
    CANONICALISATION_ERROR_KINDS,
    CanonicalisationError,
    TRACKING_PARAMS,
    canonicalise,
    dedupe_by_canonical,
)

# (raw, expected) where expected is either the canonical string, or a
# ("error", kind) tuple for a raw input that must be refused.
CANONICAL_FORM_TABLE: list[tuple[str, object]] = [
    # --- Rule: control characters (step 1) ---
    ("http://example.com/\n/page", ("error", "control_character")),
    ("http://example.com/\tpath", ("error", "control_character")),
    ("http://example.com/page\r\ndata", ("error", "control_character")),
    ("  http://example.com/  ", "http://example.com/"),
    ("http://example.com/a\x01b", ("error", "control_character")),
    # --- Rule: scheme (step 2) ---
    ("HTTP://Example.COM:80/A", "http://example.com/A"),
    ("FTP://example.com/", ("error", "scheme")),
    ("file:///etc/passwd", ("error", "scheme")),
    ("javascript:alert(1)", ("error", "scheme")),
    ("//example.com/path", ("error", "scheme")),
    ("gopher://example.com/", ("error", "scheme")),
    ("data:text/plain;base64,SGVsbG8=", ("error", "scheme")),
    # --- Rule: userinfo (step 3) ---
    ("http://user:pw@example.com/", ("error", "userinfo")),
    (
        "http://trusted.example@169.254.169.254/latest/meta-data/",
        ("error", "userinfo"),
    ),
    ("https://a@b@example.com/", ("error", "userinfo")),
    ("http://evil.com@127.0.0.1/", ("error", "userinfo")),
    # --- Rule: host (step 4) ---
    ("https://example.com.:443/", "https://example.com/"),
    ("http:///path", ("error", "host")),
    ("http://exa]mple.com/", ("error", "host")),
    ("http://[::1/", ("error", "host")),
    ("http://ex..ample.com/", ("error", "host")),
    # --- Rule: IDNA (step 5) ---
    ("http://xn--bcher-kva.example/", "http://xn--bcher-kva.example/"),
    ("http://bücher.example/", "http://xn--bcher-kva.example/"),
    ("http://xn--/path", ("error", "idna")),
    ("http://" + "a" * 64 + ".example/", ("error", "idna")),
    # --- Rule: port (step 6) ---
    ("http://example.com:0/", ("error", "port")),
    ("http://example.com:70000/", ("error", "port")),
    ("http://example.com:abc/", ("error", "port")),
    ("http://example.com:8080/", "http://example.com:8080/"),
    ("https://example.com:443/", "https://example.com/"),
    # --- Rule: path (step 7) ---
    ("http://example.com/a/./b/../c", "http://example.com/a/c"),
    ("http://example.com/a/%2e%2e/b", "http://example.com/b"),
    ("http://example.com/%7euser", "http://example.com/~user"),
    ("http://example.com/%2f", "http://example.com/%2F"),
    ("http://example.com", "http://example.com/"),
    ("http://example.com/A%2fB/c", "http://example.com/A%2FB/c"),
    (
        "http://example.com/path%20with%20space",
        "http://example.com/path%20with%20space",
    ),
    # --- Rule: query (step 8) ---
    (
        "http://example.com?b=2&a=1&utm_source=x",
        "http://example.com/?a=1&b=2",
    ),
    (
        "http://example.com/?utm_source=x&utm_medium=y",
        "http://example.com/",
    ),
    (
        "http://example.com/?page=2&id=7",
        "http://example.com/?id=7&page=2",
    ),
    ("http://example.com/?a=2&a=1", "http://example.com/?a=1&a=2"),
    ("http://example.com/?B=1&a=2", "http://example.com/?B=1&a=2"),
    ("http://example.com/?Ref_Src=abc", "http://example.com/"),
    # --- Rule: fragment (step 9) ---
    ("http://example.com/#frag", "http://example.com/"),
    ("http://example.com/page#", "http://example.com/page"),
    (
        "http://example.com/page?x=1#section2",
        "http://example.com/page?x=1",
    ),
]


@pytest.mark.parametrize("raw,expected", CANONICAL_FORM_TABLE)
def test_canonical_form_table(raw: str, expected: object) -> None:
    if isinstance(expected, tuple) and expected[0] == "error":
        _, kind = expected
        with pytest.raises(CanonicalisationError) as exc_info:
            canonicalise(raw)
        assert exc_info.value.kind == kind
        return

    result = canonicalise(raw)
    assert result == expected
    # INV-KNOW-0003 / TASK-0015 forward constraint: canonicalise is
    # idempotent — the canonical form of a canonical form is itself,
    # because it becomes the key of knowledge_pages.canonical_url.
    assert canonicalise(result) == result


def test_every_canonicalisation_error_kind_is_exercised() -> None:
    exercised = {
        expected[1]
        for _raw, expected in CANONICAL_FORM_TABLE
        if isinstance(expected, tuple) and expected[0] == "error"
    }
    assert exercised == CANONICALISATION_ERROR_KINDS


def test_tracking_params_are_a_closed_deny_list() -> None:
    assert isinstance(TRACKING_PARAMS, frozenset)
    sample = {"utm_source", "utm_medium", "gclid", "fbclid", "msclkid", "ttclid"}
    assert sample <= TRACKING_PARAMS

    # A parameter NOT on the closed list survives canonicalisation — the
    # point of the test is that the list is closed and additive-only,
    # not that it is long.
    assert canonicalise("http://example.com/?page=2") == (
        "http://example.com/?page=2"
    )
    assert canonicalise("http://example.com/?id=7") == "http://example.com/?id=7"


def test_dedupe_collapses_equivalent_forms() -> None:
    urls = [
        "HTTP://Example.com/a/./b",
        "http://example.com/A/../a/b",
        "http://example.com/a/b#frag",
        "http://example.com/a/b?utm_source=x",
        "http://example.com/a/c",
        "http://example.com/z",
    ]
    deduped = dedupe_by_canonical(urls)
    assert len(deduped) == 3
    assert deduped == [
        "http://example.com/a/b",
        "http://example.com/a/c",
        "http://example.com/z",
    ]


def test_userinfo_is_refused_at_canonicalisation() -> None:
    raw = "http://trusted.example@169.254.169.254/latest/meta-data/"
    with pytest.raises(CanonicalisationError) as exc_info:
        canonicalise(raw)
    assert exc_info.value.kind == "userinfo"
    assert "trusted.example" not in str(exc_info.value)
