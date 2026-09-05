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
    # §14.6 step 2: "host lowercased and IDNA-encoded" — lowercase comes
    # FIRST, so an upper-case ACE prefix (`XN--`) is one host with its
    # lower-case spelling on EVERY Python. (Python <= 3.12's stdlib
    # `encodings.idna.ToUnicode` matches the ACE prefix case-sensitively;
    # 3.13+ lowercases first — the codec must not decide policy.)
    ("http://XN--BCHER-KVA.Example/", "http://xn--bcher-kva.example/"),
    ("http://xn--/path", ("error", "idna")),
    ("http://" + "a" * 64 + ".example/", ("error", "idna")),
    # Follow-up pin: total host length capped at 253 octets after IDNA
    # (the DNS wire-format limit) — a 271-char name previously passed
    # straight through with no length check at all.
    (
        "http://" + ".".join(["a" * 63, "a" * 63, "a" * 63, "a" * 61]) + "/",
        "http://" + ".".join(["a" * 63, "a" * 63, "a" * 63, "a" * 61]) + "/",
    ),  # exactly 253 octets — boundary, must still pass
    (
        "http://" + ".".join(["a" * 63, "a" * 63, "a" * 63, "a" * 62]) + "/",
        ("error", "host"),
    ),  # 254 octets — one over the limit, refused
    # --- Rule: port (step 6) ---
    ("http://example.com:0/", ("error", "port")),
    ("http://example.com:70000/", ("error", "port")),
    ("http://example.com:abc/", ("error", "port")),
    ("http://example.com:8080/", "http://example.com:8080/"),
    ("https://example.com:443/", "https://example.com/"),
    # Review defect (a)/(b): `str.isdigit()` is true for non-ASCII
    # Unicode digits, but `int()` on them raises a bare ValueError —
    # port validation must be ASCII-digits-only and fail closed with a
    # CanonicalisationError(kind="port"), never a raw ValueError.
    ("https://example.com:²/", ("error", "port")),  # superscript two
    ("https://example.com:٢٨/", ("error", "port")),  # Arabic-Indic "28"
    ("https://example.com:٢٠/", ("error", "port")),  # Arabic-Indic "20"
    # --- Rule: host (step 4), reg-name charset (review defect c) ---
    # A raw space is ASCII and IDNA's per-label ToASCII happily passes
    # an all-ASCII label through unchanged (verified: `"ex ample".encode
    # ("idna")` does NOT raise) — so a reg-name charset check AFTER IDNA
    # is required to catch this, not IDNA encoding alone.
    ("https://ex ample.com/", ("error", "host")),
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
    # Follow-up pin: current invalid-escape behaviour, made explicit
    # rather than incidental. A malformed `%XX` escape's "%" is treated
    # as a raw disallowed character (percent-encoded to "%25" by
    # `_percent_encode_disallowed`) and the trailing non-hex/short tail
    # is left as literal text — never silently dropped or passed through
    # as an unescaped "%".
    ("http://example.com/%zz", "http://example.com/%25zz"),
    ("http://example.com/%2", "http://example.com/%252"),
    # Review defect (d): RFC 3986 §5.2.4 dot-segment removal keeps a
    # trailing slash when the LAST segment removed was "." or "..".
    # Verified against a literal transcription of the RFC 3986 §5.2.4
    # pseudocode (case C: "/a/b/.." matches the "/.." replace-with-"/"
    # + pop-last-output-segment rule -> "/a/"; case B: "/a/b/." matches
    # the "/." replace-with-"/" rule but does NOT pop a segment, because
    # a bare "." never removes the PRECEDING segment -> "/a/b/", not
    # "/a/"). Flagged to the reviewer: their stated expectation for
    # "/a/b/." -> "/a/" does not match the RFC pseudocode traced by hand
    # and cross-checked with a standalone implementation of that exact
    # pseudocode; "/a/b/." -> "/a/b/" is what ships here.
    ("http://example.com/a/b/..", "http://example.com/a/"),
    ("http://example.com/a/b/.", "http://example.com/a/b/"),
    # Review defect (f): a raw disallowed character in the path/query is
    # percent-encoded BEFORE normalisation (docs/specs/phase2-contracts.md
    # §14.6 rule 4, owner-decision sentence added 2026-08-29) — so a raw
    # space and its already-percent-encoded spelling canonicalise
    # identically.
    ("http://example.com/a b", "http://example.com/a%20b"),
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
    # Review defect (f), query side.
    ("http://example.com/?q=a b", "http://example.com/?q=a%20b"),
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


# Literal transcription of `docs/specs/phase2-contracts.md` §14.6's
# tracking-parameter deny list, copied independently of `canonical.py`'s
# own `TRACKING_PARAMS` definition — a subset check (`sample <=
# TRACKING_PARAMS`) proves membership, not closure. This proves closure:
# the module's set and the contract's list must be EQUAL, so an
# unreviewed addition or removal on either side fails the build.
_CONTRACT_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "utm_source_platform",
        "utm_creative_format",
        "utm_marketing_tactic",
        "gclid",
        "gbraid",
        "wbraid",
        "dclid",
        "fbclid",
        "msclkid",
        "twclid",
        "ttclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "yclid",
        "_hsenc",
        "_hsmi",
        "vero_id",
        "vero_conv",
        "ref_src",
        "ref_url",
        "s_kwcid",
        "mkt_tok",
        "oly_enc_id",
        "oly_anon_id",
        "icid",
        "spm",
        "scm",
    }
)


def test_tracking_params_are_a_closed_deny_list() -> None:
    assert isinstance(TRACKING_PARAMS, frozenset)
    # Closed, not just "contains a sample" — a subset check cannot catch
    # an accidental extra entry, only set equality can.
    assert TRACKING_PARAMS == _CONTRACT_TRACKING_PARAMS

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


def test_dedupe_drops_an_unparseable_url_instead_of_crashing() -> None:
    urls = [
        "http://example.com/a",
        "not a url at all",
        "ftp://example.com/b",
        "http://example.com/a",  # duplicate of the first
        "http://example.com/c",
    ]
    deduped = dedupe_by_canonical(urls)
    assert deduped == ["http://example.com/a", "http://example.com/c"]


def test_userinfo_is_refused_at_canonicalisation() -> None:
    raw = "http://trusted.example@169.254.169.254/latest/meta-data/"
    with pytest.raises(CanonicalisationError) as exc_info:
        canonicalise(raw)
    assert exc_info.value.kind == "userinfo"
    assert "trusted.example" not in str(exc_info.value)


def test_uppercase_ace_label_is_one_host_under_a_case_sensitive_idna_codec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behavioural sibling of the `XN--BCHER-KVA` table row, runnable on
    any Python: shim the stdlib codec's `ToUnicode` to Python 3.12's
    case-SENSITIVE ACE-prefix check (an upper-case `XN--` label is passed
    through undecoded), and require §14.6 step 2's outcome regardless —
    `canonicalise` must lowercase BEFORE it asks the codec anything, so
    the policy decision cannot vary with the interpreter's codec."""
    import encodings.idna as stdlib_idna

    real_to_unicode = stdlib_idna.ToUnicode

    def case_sensitive_to_unicode(label: bytes | str) -> str:
        if isinstance(label, bytes) and not label.startswith(b"xn--"):
            return str(label, "ascii")
        return real_to_unicode(label)

    monkeypatch.setattr(stdlib_idna, "ToUnicode", case_sensitive_to_unicode)
    assert canonicalise("http://XN--BCHER-KVA.Example/") == "http://xn--bcher-kva.example/"
    assert canonicalise("http://xn--bcher-kva.example/") == "http://xn--bcher-kva.example/"
    # The shim is faithful: a genuinely bad ACE label is still refused.
    with pytest.raises(CanonicalisationError) as exc_info:
        canonicalise("http://XN--/path")
    assert exc_info.value.kind == "idna"
