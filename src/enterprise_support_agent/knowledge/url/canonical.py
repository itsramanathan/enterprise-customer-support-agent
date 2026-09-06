"""URL canonicaliser (TASK-0014.2, `docs/specs/phase2-contracts.md`
§14.5 "URL admission" / §14.6 "Canonical form", ADR 0040). A **pure**
module — no I/O, no sockets, no DNS, no `httpx` — that turns a raw URL
string into one canonical form and refuses the URLs that must never
reach the fetcher. Everything downstream (redirect targets in the
fetcher, sitemap `<loc>` entries, and page identity in TASK-0015's
`knowledge_pages.canonical_url UNIQUE(source_id, canonical_url)`)
depends on two URLs that mean the same page producing byte-identical
strings out of this module.

This module does not classify a host as public/private, does not decide
`allowed_ports`/`allowed_domains` policy, and does not resolve a name to
an address — that is `knowledge/url/address_policy.py` (TASK-0014.3) and
the fetcher (TASK-0014.4)'s job. This module is about *form only*: it
would canonicalise `http://169.254.169.254/` just fine (a syntactically
valid `http` URL with a syntactically valid host); refusing it is
`address_policy`'s decision, made once resolution/classification
actually run.

**IDNA choice, deliberate (brief §"The rules, spelled out", step 5):**
this module uses the **stdlib** `str.encode("idna")` / `bytes.decode(
"idna")` codec — IDNA-2003, not UTS-46 — guarded by
`try/except (UnicodeError, UnicodeDecodeError)`. What matters for a
security kernel's admission step is **fail-closed** behaviour (a host
this codec cannot encode is refused outright, never guessed at or
passed through unchanged) rather than UTS-46's fuller Unicode fidelity.
Do not "upgrade" this silently to the third-party `idna` package — that
would be a `pyproject.toml` change, and `pyproject.toml` is owned by
TASK-0014.4; report the need rather than making it here.
The stdlib codec's behaviour is NOT identical across interpreters:
`ToUnicode` matches the `xn--` ACE prefix case-sensitively on Python
<= 3.12 and case-insensitively on 3.13+. `_idna_encode_host` therefore
lowercases every label BEFORE handing it to the codec (the §14.6 step 2
order), so the admission verdict cannot depend on which Python runs it
(CI-D, 2026-09-05).

Manual authority/path/query parsing (rather than trusting
`urllib.parse.urlsplit`'s `.hostname`/`.port` properties) is deliberate:
`urlsplit` is lenient by design — it happily accepts unbalanced IPv6
brackets, tolerates a doubled `@`, and does not validate a port until
`.port` is touched (which then raises `ValueError` rather than something
this module can turn into a `CanonicalisationError` with a clean
`kind`). `urlsplit` is still used to split off the scheme up front, but
authority/path/query/fragment boundaries below are found with plain
string search so every refusal happens with an explicit reason.
"""
from __future__ import annotations

import ipaddress
from typing import Iterable
from urllib.parse import urljoin

__all__ = [
    "CANONICALISATION_ERROR_KINDS",
    "TRACKING_PARAMS",
    "CanonicalisationError",
    "canonicalise",
    "resolve_relative",
    "same_registrable_host",
    "dedupe_by_canonical",
]

# Closed set of refusal reasons (docs/specs/phase2-contracts.md §14.6:
# "Canonicalisation refusals are likewise a closed set of kinds"). String
# constants, never `enum.Enum` — repo-wide discipline pinned by
# `tests/invariants`' `status_enums` category (see
# `ports/malware_scanner.py`'s `ScanStatus` for the precedent this
# mirrors).
CANONICALISATION_ERROR_KINDS: frozenset[str] = frozenset(
    {
        "control_character",
        "scheme",
        "userinfo",
        "host",
        "idna",
        "port",
    }
)

# §14.6's closed, enumerated tracking-parameter deny list, copied
# VERBATIM from the contract (not a `utm_*` pattern — see the contract's
# own reasoning: a pattern cannot be asserted against and would silently
# swallow a future meaningful parameter). `ref` is deliberately absent:
# §14.6 never listed a bare `ref` entry; the brief that proposed this
# subtask did, and an owner decision on 2026-08-29 (commit 5535606)
# withdrew it from the brief because it is meaningful navigation state
# on many sites, not tracking noise. Where this module and that brief
# disagree, the contract (§14.6, as landed by commit 5535606) wins.
TRACKING_PARAMS: frozenset[str] = frozenset(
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

_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_HEX_DIGITS = frozenset("0123456789ABCDEFabcdef")
_DEFAULT_PORTS = {"http": 80, "https": 443}

# RFC 3986 sub-delims, and the raw-character allow-lists for path/query
# (review defect f): a raw character OUTSIDE these sets is percent-
# encoded before `_normalize_percent_encoding` runs, so a raw space and
# its already-percent-encoded spelling canonicalise to the same string.
_SUB_DELIMS = frozenset("!$&'()*+,;=")
_ALLOWED_RAW_PATH = _UNRESERVED | _SUB_DELIMS | frozenset(":@/")
_ALLOWED_RAW_QUERY = _UNRESERVED | _SUB_DELIMS | frozenset(":@/?")

# RFC 3986 §3.2.2 reg-name = *( unreserved / pct-encoded / sub-delims ).
# Applied AFTER IDNA encoding (review defect c): IDNA's per-label
# ToASCII passes an all-ASCII label through unchanged even when it
# contains a character reg-name forbids (a raw space, for example,
# does not raise from `"ex ample".encode("idna")`), so IDNA success
# alone does not prove the host is a well-formed reg-name.
_ALLOWED_HOST_CHARS = _UNRESERVED | _SUB_DELIMS | frozenset("%.")


class CanonicalisationError(ValueError):
    """Raised by `canonicalise`/`resolve_relative` for a URL that cannot
    be canonicalised. `kind` is always a member of
    `CANONICALISATION_ERROR_KINDS`. The message is built to never
    include a credential (userinfo) portion of the offending URL."""

    def __init__(self, kind: str, message: str = "") -> None:
        if kind not in CANONICALISATION_ERROR_KINDS:  # pragma: no cover
            raise ValueError(f"unknown CanonicalisationError kind: {kind!r}")
        self.kind = kind
        super().__init__(message or f"cannot canonicalise URL: {kind}")


def _strip_edge_whitespace_and_controls(raw: str) -> str:
    """Strip ASCII whitespace and control characters from the two
    edges only. An occurrence that survives this (i.e. one that is not
    at either edge) is refused by the caller — see the module-level
    "control_character" step."""

    def _is_strippable(ch: str) -> bool:
        return ord(ch) < 0x21 or ord(ch) == 0x7F

    start, end = 0, len(raw)
    while start < end and _is_strippable(raw[start]):
        start += 1
    while end > start and _is_strippable(raw[end - 1]):
        end -= 1
    return raw[start:end]


def _normalize_percent_encoding(s: str) -> str:
    """Percent-encoding normalisation shared by path and query: decode
    every `%XX` whose byte is in the unreserved set (`A-Za-z0-9-._~`)
    back to its literal character; uppercase the hex digits of every
    escape that is NOT decoded. A reserved character (e.g. `%2F` for
    `/`) is never decoded into its literal form — decoding it would be a
    directory-traversal-shaped bypass of any path rule layered on top
    later."""
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if (
            ch == "%"
            and i + 2 < n
            and s[i + 1] in _HEX_DIGITS
            and s[i + 2] in _HEX_DIGITS
        ):
            hex_digits = s[i + 1 : i + 3]
            byte_val = int(hex_digits, 16)
            decoded_ch = chr(byte_val)
            if decoded_ch in _UNRESERVED:
                out.append(decoded_ch)
            else:
                out.append("%" + hex_digits.upper())
            i += 3
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _percent_encode_disallowed(s: str, allowed: frozenset[str]) -> str:
    """Percent-encode every character NOT in `allowed`, leaving an
    already-well-formed `%XX` escape untouched (it is normalised
    separately by `_normalize_percent_encoding`). Runs BEFORE that
    normalisation step so a raw disallowed character (a literal space,
    say) and its already-percent-encoded spelling converge on the same
    canonical string (`docs/specs/phase2-contracts.md` §14.6 rule 4,
    owner decision 2026-08-29)."""
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if (
            ch == "%"
            and i + 2 < n
            and s[i + 1] in _HEX_DIGITS
            and s[i + 2] in _HEX_DIGITS
        ):
            out.append(s[i : i + 3])
            i += 3
            continue
        if ch in allowed:
            out.append(ch)
        else:
            for byte in ch.encode("utf-8"):
                out.append("%%%02X" % byte)
        i += 1
    return "".join(out)


def _resolve_dot_segments(path: str) -> str:
    """RFC 3986 §5.2.4 dot-segment removal, applied AFTER percent-
    decoding (`%2e`/`%2E` decode to literal `.` because `.` is itself in
    the unreserved set) — so `/a/%2e%2e/b` collapses exactly like
    `/a/../b`. Doing dot-segment resolution before decoding would leave
    the encoded form un-collapsed.

    This is a literal transcription of the RFC 3986 §5.2.4 pseudocode
    (cases A-E), NOT a naive split-on-"/"-and-stack approach: the naive
    approach loses the distinction between a `..`/`.` segment that ends
    the path (which must leave a TRAILING SLASH behind — `/a/b/..` ->
    `/a/`, not `/a`) and one that doesn't. Review defect (d), TASK-
    0014.2, caught this: the first implementation shipped here dropped
    the trailing slash in exactly this case."""
    output = ""
    while path:
        if path.startswith("../"):
            path = path[3:]
        elif path.startswith("./"):
            path = path[2:]
        elif path.startswith("/./"):
            path = "/" + path[3:]
        elif path == "/.":
            path = "/"
        elif path.startswith("/../"):
            path = "/" + path[4:]
            if "/" in output:
                output = output[: output.rindex("/")]
            else:
                output = ""
        elif path == "/..":
            path = "/"
            if "/" in output:
                output = output[: output.rindex("/")]
            else:
                output = ""
        elif path in (".", ".."):
            path = ""
        else:
            if path.startswith("/"):
                idx = path.find("/", 1)
            else:
                idx = path.find("/")
            if idx == -1:
                seg, path = path, ""
            else:
                seg, path = path[:idx], path[idx:]
            output += seg
    if not output.startswith("/"):
        output = "/" + output
    return output


def _idna_encode_host(host_literal: str) -> str:
    """Per-label IDNA-2003 processing of a name host (never called for
    an IPv6 bracket literal). A label already spelled `xn--...` is kept
    (lower-cased — §14.6 step 2 lowercases BEFORE IDNA) but must
    ROUND-TRIP (`decode("idna").encode("idna")` returns the identical
    bytes) — encoding an already-punycode label a second time is not the
    same operation as validating it, and this module fails closed rather
    than silently re-encoding.

    The round-trip is run on the LOWER-CASED label, never the original
    spelling: Python <= 3.12's `encodings.idna.ToUnicode` matches the
    ACE prefix case-sensitively (an `XN--` label passes through
    undecoded, so its re-encoding never equals the lower-cased bytes),
    while 3.13+ lowercases first. Feeding the codec the already-lowered
    label makes the policy decision identical on every interpreter."""
    labels = host_literal.split(".")
    encoded_labels: list[str] = []
    for label in labels:
        if label == "":
            raise CanonicalisationError("host", "empty label in host")
        lowered = label.lower()
        if lowered.startswith("xn--"):
            try:
                decoded = lowered.encode("ascii").decode("idna")
                reencoded = decoded.encode("idna")
            except (UnicodeError, UnicodeDecodeError) as exc:
                raise CanonicalisationError("idna", "xn-- label does not round-trip") from exc
            if reencoded != lowered.encode("ascii"):
                raise CanonicalisationError("idna", "xn-- label does not round-trip")
            encoded_labels.append(lowered)
        else:
            try:
                encoded = label.encode("idna")
            except (UnicodeError, UnicodeDecodeError) as exc:
                raise CanonicalisationError("idna", "label fails IDNA-2003 encoding") from exc
            encoded_labels.append(encoded.decode("ascii").lower())
    return ".".join(encoded_labels)


def canonicalise(raw: str) -> str:  # noqa: C901 - single linear pipeline, deliberately not split
    """Return `raw`'s canonical absolute URL string. Raises
    `CanonicalisationError` for a URL that cannot be canonicalised
    (unsupported scheme, userinfo present, unparseable host, bad IDNA,
    a raw control character, or a malformed port). Steps run in the
    order documented in the module docstring / §14.6; each step's
    output feeds the next."""
    # Step 1: edge whitespace/control strip, then refuse any control
    # character that survives (including an embedded tab/CR/LF) —
    # strip-and-continue is exactly how a deny list gets bypassed.
    stripped = _strip_edge_whitespace_and_controls(raw)
    for ch in stripped:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise CanonicalisationError("control_character")

    # Step 2: scheme. Manual "://" search rather than urlsplit(), so a
    # scheme-relative "//host/path" and a colon-only scheme like
    # "javascript:..." are both refused with a clean reason instead of
    # urlsplit's lenient guess.
    if "://" in stripped:
        scheme, rest = stripped.split("://", 1)
        scheme_l = scheme.lower()
        if scheme_l not in ("http", "https"):
            raise CanonicalisationError("scheme", f"unsupported scheme {scheme_l!r}")
    elif stripped.startswith("//"):
        raise CanonicalisationError("scheme", "scheme-relative URL has no base")
    else:
        candidate = stripped.split(":", 1)[0].split("/", 1)[0].lower()
        raise CanonicalisationError("scheme", f"unsupported scheme {candidate!r}")

    # Authority is everything up to the first of "/", "?", "#" (or the
    # end of the string); the remainder carries path/query/fragment.
    boundary = len(rest)
    for sep in ("/", "?", "#"):
        pos = rest.find(sep)
        if pos != -1 and pos < boundary:
            boundary = pos
    authority = rest[:boundary]
    remainder = rest[boundary:]

    # Step 3: userinfo. Refused BEFORE any host interpretation, so
    # "http://evil.com@127.0.0.1/" never gets parsed as host
    # "evil.com" — and the exception message below never repeats the
    # credential portion.
    if "@" in authority:
        raise CanonicalisationError("userinfo", "authority carries userinfo")

    # Step 4: host (+ port token extraction). Manual parsing: an IPv6
    # literal must be bracketed and the bracket must close; anything
    # else with a stray "[" or "]" is refused as malformed, never
    # guessed at.
    is_ipv6 = False
    if authority.startswith("["):
        close = authority.find("]")
        if close == -1:
            raise CanonicalisationError("host", "unterminated IPv6 literal")
        host_literal = authority[1:close]
        tail = authority[close + 1 :]
        if tail == "":
            port_str: str | None = None
        elif tail.startswith(":"):
            port_str = tail[1:]
        else:
            raise CanonicalisationError("host", "unexpected characters after IPv6 literal")
        addr_part = host_literal.partition("%")[0]
        try:
            ipaddress.IPv6Address(addr_part)
        except ValueError as exc:
            raise CanonicalisationError("host", "invalid IPv6 literal") from exc
        is_ipv6 = True
    else:
        if "[" in authority or "]" in authority:
            raise CanonicalisationError("host", "bracket outside a valid IPv6 literal")
        if ":" in authority:
            host_literal, _, port_str = authority.partition(":")
            if ":" in port_str:
                raise CanonicalisationError("host", "malformed authority")
        else:
            host_literal, port_str = authority, None

    if host_literal == "":
        raise CanonicalisationError("host", "empty host")

    if is_ipv6:
        host_out = "[" + host_literal.lower() + "]"
    else:
        # Trailing dot stripped (exactly one) before empty-label /
        # IDNA checks — "example.com." and "example.com" are one host.
        if host_literal.endswith("."):
            host_literal = host_literal[:-1]
            if host_literal == "":
                raise CanonicalisationError("host", "host is only a dot")
        # Step 5: IDNA (per label, with the xn-- round-trip rule).
        host_out = _idna_encode_host(host_literal)
        # reg-name charset check, AFTER IDNA (review defect c): IDNA's
        # per-label ToASCII passes an all-ASCII label through unchanged
        # even when it contains a character reg-name forbids (a raw
        # space does not raise from `.encode("idna")`), so IDNA success
        # alone does not prove `host_out` is a well-formed reg-name.
        for ch in host_out:
            if ch not in _ALLOWED_HOST_CHARS:
                raise CanonicalisationError(
                    "host", "host contains a character outside the reg-name charset"
                )
        # DNS wire-format limit (RFC 1035 §3.1): a domain name is at
        # most 255 octets on the wire, which is 253 octets of dotted
        # presentation-format text (255 minus the root label's length
        # octet and the trailing root-length-zero octet). Follow-up
        # review pin: a 271-char name previously passed through with no
        # length check at all.
        if len(host_out) > 253:
            raise CanonicalisationError("host", "host exceeds 253 octets (DNS limit)")

    # Step 6: port. Scheme default removed; anything else validated
    # and kept. `str.isdigit()` is true for non-ASCII Unicode digits
    # (e.g. U+00B2 SUPERSCRIPT TWO, Arabic-Indic digits) that `int()`
    # cannot parse and raises a bare ValueError for — review defect
    # (a)/(b). `isascii()` first makes this fail closed with a clean
    # CanonicalisationError instead of leaking a ValueError.
    port_out: int | None
    if port_str is not None:
        if port_str == "" or not (port_str.isascii() and port_str.isdigit()):
            raise CanonicalisationError("port", "port is not a positive integer")
        port_val = int(port_str)
        if port_val < 1 or port_val > 65535:
            raise CanonicalisationError("port", "port out of range")
        default_port = _DEFAULT_PORTS[scheme_l]
        port_out = None if port_val == default_port else port_val
    else:
        port_out = None

    # Split remainder into path / query / fragment.
    path_part = remainder
    fragment_part = ""
    if "#" in path_part:
        path_part, _, fragment_part = path_part.partition("#")
    del fragment_part  # Step 9: fragment removed unconditionally.
    query_part = ""
    if "?" in path_part:
        path_part, _, query_part = path_part.partition("?")
    if path_part == "":
        path_part = "/"

    # Step 7: path. A raw disallowed character is percent-encoded FIRST
    # (review defect f), then percent-encoding is normalised, THEN
    # dot-segments are resolved (order matters — see
    # `_resolve_dot_segments`'s docstring).
    raw_encoded_path = _percent_encode_disallowed(path_part, _ALLOWED_RAW_PATH)
    decoded_path = _normalize_percent_encoding(raw_encoded_path)
    path_out = _resolve_dot_segments(decoded_path)
    if path_out == "":
        path_out = "/"

    # Step 8: query. Tracking params dropped (case-insensitive on the
    # key), remaining pairs sorted by (key, value), repeated keys kept.
    query_out = ""
    if query_part:
        pairs: list[tuple[str, str]] = []
        for token in query_part.split("&"):
            if token == "":
                continue
            if "=" in token:
                key, _, value = token.partition("=")
            else:
                key, value = token, ""
            key_norm = _normalize_percent_encoding(
                _percent_encode_disallowed(key, _ALLOWED_RAW_QUERY)
            )
            value_norm = _normalize_percent_encoding(
                _percent_encode_disallowed(value, _ALLOWED_RAW_QUERY)
            )
            if key_norm.lower() in TRACKING_PARAMS:
                continue
            pairs.append((key_norm, value_norm))
        pairs.sort(key=lambda kv: (kv[0], kv[1]))
        query_out = "&".join(f"{k}={v}" for k, v in pairs)

    host_and_port = host_out if port_out is None else f"{host_out}:{port_out}"
    result = f"{scheme_l}://{host_and_port}{path_out}"
    if query_out:
        result += "?" + query_out
    return result


def resolve_relative(base_canonical: str, location: str) -> str:
    """RFC 3986 §5.3 resolution of `location` against `base_canonical`
    (`urllib.parse.urljoin` is an acceptable joiner for this — it does
    no I/O), followed by the full `canonicalise` pipeline. A `location`
    that resolves to a non-http(s) scheme refuses exactly as
    `canonicalise` would. Used by the fetcher for `Location:` headers
    and by the sitemap reader for `<loc>` entries."""
    joined = urljoin(base_canonical, location)
    return canonicalise(joined)


def _host_of(canonical_url: str) -> str:
    """Extract the host (with brackets, if IPv6) from an ALREADY
    canonical URL string. Not a general-purpose parser — callers must
    canonicalise first."""
    without_scheme = canonical_url.split("://", 1)[1]
    authority = without_scheme.split("/", 1)[0]
    if authority.startswith("["):
        return authority[: authority.index("]") + 1]
    return authority.split(":", 1)[0]


def same_registrable_host(a: str, b: str) -> bool:
    """Whether `a` and `b` canonicalise to the same registrable host.

    Deliberately conservative: this compares canonical hosts directly
    after stripping a single leading `www.` label. It does NOT parse a
    public-suffix list — a real PSL either ships a bundled, regularly
    stale table or requires a network fetch, and this module is pure
    (no I/O, `docs/specs/phase2-contracts.md` §14.6 scope). Callers that
    need true registrable-domain equality (e.g. `co.uk`-style two-label
    public suffixes) must layer that on top; this function only proves
    "these two canonical hosts are the same host, modulo `www.`"."""

    def _strip_www(host: str) -> str:
        return host[4:] if host.startswith("www.") else host

    host_a = _strip_www(_host_of(canonicalise(a)))
    host_b = _strip_www(_host_of(canonicalise(b)))
    return host_a == host_b


def dedupe_by_canonical(urls: Iterable[str]) -> list[str]:
    """Order-preserving de-duplication by canonical form: the first
    occurrence of each canonical form wins, and the returned list holds
    canonical strings (the value every occurrence in a group reduces
    to, and the value downstream code — sitemap ingestion, TASK-0015's
    `knowledge_pages.canonical_url` — actually needs). A `url` that
    fails to canonicalise is DROPPED rather than raised: this mirrors
    §14.8's "sitemap entries outside allowed_domains are dropped, not
    fatal" posture for the same kind of remote-input list."""
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        try:
            canonical = canonicalise(url)
        except CanonicalisationError:
            continue
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out
