"""Address policy for the outbound fetch kernel (TASK-0014,
`docs/specs/phase2-contracts.md` §14.2, ADR 0040). Answers exactly one
question — *may we connect to this address?* — for a resolved address
literal handed back by DNS and for a host that is already an address
literal in the URL, in every notation an attacker can write one.

**This module resolves nothing, opens no socket and reads no setting.**
Its entire dependency set is `ipaddress` and `re`; it imports nothing
from the rest of this repo. That is a structural property, not a
stylistic one: `.4`'s `tests/invariants/test_outbound_fetch_single_egress
.py` asserts this file imports neither `socket` nor `ssl` nor `httpx`, in
the same shape as `adapters/knowledge/parser_policy.py`'s
bytes-only discipline. `socket.getaddrinfo` is in particular *not*
available to us here — it is the very component whose parsing ambiguity
this module defends against, and calling it would make the policy
impure and untestable offline.

The forbidden ranges are deliberately **not configurable**. Plan §6:
"Revision 1's env allowlist is withdrawn." A setting that lets an
operator permit a range is the bypass this task exists to remove.

Why this does not do more
-------------------------
It does not canonicalise (that is `canonical.py`), does not decide
`allowed_domains` or `allowed_ports` (that is the fetcher's policy
object), and does not raise — it returns a verdict. `.4` calls it and
must never re-implement or "supplement" a range test; a second range
test in a second place is how the two drift apart.

Why ambiguity is itself a refusal
---------------------------------
`0x7f.1` may be loopback today and a public address after one edit. The
refusal is about the **notation**, not the address, because the notation
is what makes two parsers disagree — `int(host, 0)`, `socket.inet_aton`
and a resolver each accept a different subset of the numeric spellings,
and an SSRF filter that parses with one and connects with another is
bypassed by the gap. So every non-dotted-quad IPv4 spelling is
`ambiguous_literal` **whatever it decodes to**: `134744072` (8.8.8.8,
perfectly public) is refused for the same reason `2130706433` is. The
notation refusal also takes precedence over the range: `0x7f000001` is
reported `ambiguous_literal`, not `loopback`, because that is the
stronger and more stable statement about the input.

Correspondingly, each ambiguous notation is recognised **here**, with an
anchored regex, and refused; we never parse with one parser and hand the
original string onward to be parsed by another (see divergence 2 for why
recognising is where this stops). `int(host, 0)` is not used at any
point: it accepts `_` digit separators (`127_0_0_1`) and a leading `+`,
succeeding on strings no resolver would accept — which creates a
*different* disagreement in place of the one it closed.

Three deliberate divergences from the subtask brief. 1 and 3 are
resolved in favour of §14.2, which is binding; 2 is an implementation
detail the brief does not bind
---------------------------------------------------------------------
1. **Uncompressed IPv6 is not an ambiguous form.** §14.2 names exactly
   two ambiguity classes: "decimal, octal, hex and short-form IPv4
   literals" and "IPv6 literals carrying a zone id". The brief's Rule 2
   additionally says a v6 literal that is not "canonical compressed hex"
   is ambiguous; that would make `[0:0:0:0:0:0:0:1]` report
   `ambiguous_literal`, while the brief's own mandatory-row list files it
   under loopback. There is no real parser disagreement for uncompressed
   v6 — every parser reads it identically — so it is classified on its
   range: `[0:0:0:0:0:0:0:1]` is `loopback`.
2. **Ambiguous IPv4 spellings are recognised, not decoded.** The brief
   asks for each notation to be normalised to an `ipaddress` object and
   that object classified, with `ambiguous_literal` still reported. But
   §3b freezes `AddressVerdict` as `(allowed, reason)`: there is no field
   a decoded value could feed, and the notation refusal is unconditional,
   so the decoded address would be computed and discarded — permanently,
   not just today. Worse, a decoder living beside the recogniser would be
   a *second* implementation of the `inet_aton` grammar inside the one
   module whose purpose is that two implementations never disagree. So
   `_looks_numeric_v4` recognises the notation with an anchored regex and
   refuses; nothing decodes. The brief's two real goals survive intact and
   are pinned by table rows: never parse-then-forward-the-original (no
   caller ever receives a decoded string), and ambiguity beats range
   (`0x7f000001` -> `ambiguous_literal` not `loopback`; `134744072`,
   a public address, -> `ambiguous_literal` all the same).
3. **`private` is an explicit CIDR list, not `.is_private`.** Probed on
   the interpreter this repo runs (CPython 3.14.6, per INV-PROVIDER-0001):
   `IPv4Address("100.64.0.1").is_private` is **False** — CGNAT is not in
   the stdlib's private set on this version, so relying on the property
   would let `100.64.0.1` through to the `non_global` backstop with the
   wrong reason. In the other direction `IPv4Address("192.0.2.1")
   .is_private` is **True**, so `.is_private` would report the TEST-NETs
   and `198.18/15` as `private` where §14.2's vocabulary wants
   `reserved`. Both ranges are therefore named explicitly. This is what
   the brief's own warning ("do not rely on version-dependent properties
   for a range you can name") asks for, in both directions.

Ordering is load-bearing
------------------------
Each of these was verified against 3.14.6 and is pinned by a table row,
because a refactor that reorders the checks still passes every
`allowed is False` assertion:

- mapped/embedded **before** loopback — `::ffff:127.0.0.1.is_loopback`
  is True, but the reason must be `mapped_forbidden`;
- `metadata` **before** `link_local` (v4) and **before** `unique_local`
  (v6) — `169.254.169.254` is inside `169.254/16` and `fd00:ec2::254` is
  inside `fc00::/7`;
- `broadcast` **before** `reserved` — `255.255.255.255` is inside
  `240/4`;
- NAT64 **before** `reserved` — `64:ff9b::/96` has `.is_reserved` True
  on 3.14;
- `multicast` before the `non_global` backstop — `224.0.0.1.is_global`
  and `ff02::1.is_global` are both **True** on 3.14, so the backstop
  would never see them.

`non_global` is the backstop: after every named check, anything with
`not addr.is_global` is refused. A future stdlib that learns a new
special range then fails closed rather than opening a hole.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Sequence

__all__ = [
    "FORBIDDEN_REASONS",
    "AddressVerdict",
    "all_allowed",
    "classify_address",
    "classify_host_literal",
]


class ForbiddenReason:
    """String constants, never `enum.Enum` — repo-wide discipline pinned
    by `tests/invariants` `status_enums` category (a new `Enum` subclass
    under `src/` would be flagged there). `FORBIDDEN_REASONS` below is
    the closed vocabulary of §14.2; it is closed because an open reason
    string drifts into free text and the refusal becomes unassertable."""

    LOOPBACK = "loopback"
    LINK_LOCAL = "link_local"
    METADATA = "metadata"
    PRIVATE = "private"
    UNIQUE_LOCAL = "unique_local"
    MULTICAST = "multicast"
    RESERVED = "reserved"
    UNSPECIFIED = "unspecified"
    BROADCAST = "broadcast"
    MAPPED_FORBIDDEN = "mapped_forbidden"
    AMBIGUOUS_LITERAL = "ambiguous_literal"
    ZONE_ID = "zone_id"
    NON_GLOBAL = "non_global"


FORBIDDEN_REASONS: frozenset[str] = frozenset(
    {
        ForbiddenReason.LOOPBACK,
        ForbiddenReason.LINK_LOCAL,
        ForbiddenReason.METADATA,
        ForbiddenReason.PRIVATE,
        ForbiddenReason.UNIQUE_LOCAL,
        ForbiddenReason.MULTICAST,
        ForbiddenReason.RESERVED,
        ForbiddenReason.UNSPECIFIED,
        ForbiddenReason.BROADCAST,
        ForbiddenReason.MAPPED_FORBIDDEN,
        ForbiddenReason.AMBIGUOUS_LITERAL,
        ForbiddenReason.ZONE_ID,
        ForbiddenReason.NON_GLOBAL,
    }
)


@dataclass(frozen=True)
class AddressVerdict:
    """The answer to "may we connect to this address?" (§14.2).

    `allowed` — True only when the address is a globally routable
    address in no forbidden range and was written in an unambiguous
    notation.

    `reason` — `None` if and only if `allowed`; otherwise exactly one
    member of `FORBIDDEN_REASONS`, naming the *most specific* rule that
    refused it (see the ordering notes in the module docstring)."""

    allowed: bool
    reason: str | None


_ALLOWED = AddressVerdict(allowed=True, reason=None)


def _refuse(reason: str) -> AddressVerdict:
    return AddressVerdict(allowed=False, reason=reason)


# --------------------------------------------------------------------------
# Named ranges the stdlib does not cover, or covers differently on some
# CPython version. Every one of these is a range we can name, so we name it.
# --------------------------------------------------------------------------
_V4_METADATA = (
    ipaddress.IPv4Network("169.254.169.254/32"),  # EC2/GCE/Azure IMDS
    ipaddress.IPv4Network("169.254.170.2/32"),  # ECS task metadata
)
_V4_PRIVATE = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("100.64.0.0/10"),  # CGNAT (RFC 6598)
    ipaddress.IPv4Network("192.0.0.0/24"),  # IETF protocol assignments
)
_V4_RESERVED = (
    ipaddress.IPv4Network("240.0.0.0/4"),
    ipaddress.IPv4Network("192.0.2.0/24"),  # TEST-NET-1
    ipaddress.IPv4Network("198.51.100.0/24"),  # TEST-NET-2
    ipaddress.IPv4Network("203.0.113.0/24"),  # TEST-NET-3
    ipaddress.IPv4Network("198.18.0.0/15"),  # benchmarking (RFC 2544)
)
_V4_THIS_NETWORK = ipaddress.IPv4Network("0.0.0.0/8")
_V4_BROADCAST = ipaddress.IPv4Address("255.255.255.255")

_V6_METADATA = (ipaddress.IPv6Network("fd00:ec2::254/128"),)  # EC2 IMDSv6
_V6_UNIQUE_LOCAL = ipaddress.IPv6Network("fc00::/7")
_V6_RESERVED = (ipaddress.IPv6Network("2001:db8::/32"),)  # documentation
# Prefixes that embed an IPv4 address the local network may route somewhere
# entirely different. NAT64's well-known and local prefixes (RFC 6052/8215).
_V6_NAT64 = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
)


# --------------------------------------------------------------------------
# Anchored parsers for the ambiguous IPv4 notations. Each is total and
# explicit; none of them delegates to `int(host, 0)`.
# --------------------------------------------------------------------------
_V4_PART = re.compile(
    r"""\A(?:
        0[xX][0-9a-fA-F]*   # bare `0x` included: inet_aton reads it as zero
      | 0[0-7]*
      | [0-9]+
    )\Z""",
    re.VERBOSE,
)
_DOTTED_QUAD = re.compile(r"\A[0-9]{1,3}(?:\.[0-9]{1,3}){3}\Z")
_V6_ZONE = re.compile(r"%(?:25)?", re.IGNORECASE)


def _looks_numeric_v4(host: str) -> bool:
    """True when every dot-separated part is a number in some base — i.e.
    the string is an IPv4 literal *attempt*, even if it overflows. Used so
    that an out-of-range numeric host is refused rather than handed to a
    resolver as if it were a name.

    "A number in some base" is deliberately wider than "a number a given
    libc will accept". A bare `0x` part carries no hex digits, but
    `inet_aton` reads it as a zero octet — `getaddrinfo("0x.0.0.1")`
    returns 0.0.0.1 and `getaddrinfo("1.0x.1.1")` returns 1.0.1.1 on this
    interpreter — so `0[xX][0-9a-fA-F]*` allows the empty tail. Uppercase
    `0X.0X.0X.0X` does *not* resolve here, and is refused anyway: which
    spellings a resolver accepts is a property of the C library we are
    linked against today, and the policy must not be a function of that.

    Recognition, not decoding — see divergence 2 in the module docstring."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return False
    return all(_V4_PART.match(part) is not None for part in parts)


# --------------------------------------------------------------------------
# Range classification. Order is load-bearing — see the module docstring.
# --------------------------------------------------------------------------
def _classify_v4(addr: ipaddress.IPv4Address) -> AddressVerdict:
    if addr.is_unspecified or addr in _V4_THIS_NETWORK:
        return _refuse(ForbiddenReason.UNSPECIFIED)
    if addr == _V4_BROADCAST:  # before `reserved`: 255.255.255.255 ∈ 240/4
        return _refuse(ForbiddenReason.BROADCAST)
    if addr.is_loopback:
        return _refuse(ForbiddenReason.LOOPBACK)
    if any(addr in net for net in _V4_METADATA):  # before `link_local`
        return _refuse(ForbiddenReason.METADATA)
    if addr.is_link_local:
        return _refuse(ForbiddenReason.LINK_LOCAL)
    if addr.is_multicast:  # before the backstop: 224.0.0.1.is_global is True
        return _refuse(ForbiddenReason.MULTICAST)
    if any(addr in net for net in _V4_PRIVATE):
        return _refuse(ForbiddenReason.PRIVATE)
    if addr.is_reserved or any(addr in net for net in _V4_RESERVED):
        return _refuse(ForbiddenReason.RESERVED)
    if not addr.is_global:
        return _refuse(ForbiddenReason.NON_GLOBAL)
    return _ALLOWED


def _classify_v6(addr: ipaddress.IPv6Address) -> AddressVerdict:
    # Mapped and embedded forms first: `::ffff:127.0.0.1` reports
    # `.is_loopback` True, but the notation is the stronger statement, and a
    # mapped form is refused even when the embedded address is public — we
    # never connect over an IPv4-mapped IPv6 address.
    if addr.ipv4_mapped is not None:
        return _refuse(ForbiddenReason.MAPPED_FORBIDDEN)
    if addr.sixtofour is not None:  # 2002::/16
        return _refuse(ForbiddenReason.MAPPED_FORBIDDEN)
    if addr.teredo is not None:  # 2001::/32
        return _refuse(ForbiddenReason.MAPPED_FORBIDDEN)
    if any(addr in net for net in _V6_NAT64):  # before `reserved`
        return _refuse(ForbiddenReason.MAPPED_FORBIDDEN)
    if addr.is_unspecified:
        return _refuse(ForbiddenReason.UNSPECIFIED)
    if addr.is_loopback:
        return _refuse(ForbiddenReason.LOOPBACK)
    if any(addr in net for net in _V6_METADATA):  # before `unique_local`
        return _refuse(ForbiddenReason.METADATA)
    if addr.is_link_local:
        return _refuse(ForbiddenReason.LINK_LOCAL)
    if addr.is_multicast:  # before the backstop: ff02::1.is_global is True
        return _refuse(ForbiddenReason.MULTICAST)
    if addr in _V6_UNIQUE_LOCAL:
        return _refuse(ForbiddenReason.UNIQUE_LOCAL)
    if addr.is_reserved or any(addr in net for net in _V6_RESERVED):
        return _refuse(ForbiddenReason.RESERVED)
    if not addr.is_global:
        return _refuse(ForbiddenReason.NON_GLOBAL)
    return _ALLOWED


def classify_address(addr: str) -> AddressVerdict:
    """Classify ONE resolved address literal (§14.2).

    Intended for the strings a resolver hands back, which are canonical
    dotted-quad or canonical IPv6 — but a zone id is still refused here,
    because `getaddrinfo` really does return `fe80::1%en0` for a
    link-local answer, and an unparseable string is refused rather than
    optimistically allowed."""
    if _V6_ZONE.search(addr) is not None:
        return _refuse(ForbiddenReason.ZONE_ID)
    try:
        parsed = ipaddress.ip_address(addr)
    except ValueError:
        # Not an address at all. A resolver that returned this is not one we
        # can reason about; fail closed.
        return _refuse(ForbiddenReason.NON_GLOBAL)
    if isinstance(parsed, ipaddress.IPv4Address):
        return _classify_v4(parsed)
    return _classify_v6(parsed)


def classify_host_literal(host: str) -> AddressVerdict | None:
    """Classify a URL host that is an address literal, in any notation.

    Returns `None` **only** when the host cannot be an address literal in
    any notation — i.e. it is a name, and `.4` must resolve it and
    classify every answer. The `None` is deliberately conservative: if
    the string parses as a number in any base, or as an IPv6 literal in
    any form, it is a literal and is classified here, never handed to DNS.

    Accepts IPv6 both bracketed (`[::1]`, as it appears in a URL) and
    bare (`::1`, as `urlsplit(...).hostname` returns it)."""
    if not host:
        return None

    bracketed = host.startswith("[") and host.endswith("]")
    inner = host[1:-1] if bracketed else host

    # --- IPv6, with or without a zone id --------------------------------
    # `%25` is how a zone id survives URL-encoding; stripping only a literal
    # `%` would let that form through as an unparseable "name" and hand it to
    # DNS. Both spellings are decoded here, by hand — `urllib.parse` is not
    # imported, so that `.4`'s invariant sees a two-module dependency set.
    zone_match = _V6_ZONE.search(inner)
    if zone_match is not None:
        base = inner[: zone_match.start()]
        try:
            ipaddress.IPv6Address(base)
        except ValueError:
            return None
        return _refuse(ForbiddenReason.ZONE_ID)

    if bracketed or ":" in inner:
        try:
            parsed_v6 = ipaddress.IPv6Address(inner)
        except ValueError:
            # A bracketed host that is not an IPv6 address is not an address
            # literal in any notation; `canonical.py` refuses it upstream and
            # a resolver will refuse it downstream.
            return None
        return _classify_v6(parsed_v6)

    # --- IPv4, in any notation -------------------------------------------
    # Recognition comes FIRST and is total: if every dot-separated part is a
    # number in some base, this is an address literal and is classified here,
    # full stop. Canonicality is decided second, *inside* that branch.
    #
    # The order matters and is not cosmetic. Deciding canonicality first —
    # `if _DOTTED_QUAD.match(host): ... except ValueError: return None` —
    # was a real defect: `_DOTTED_QUAD` is only a shape test (four groups of
    # one to three digits), so `010.0.0.1` and `127.000.000.001` match it,
    # `ipaddress` then rejects them for the leading zero, and the `None`
    # handed them to DNS as *names* — where `inet_aton` reads `010.0.0.1` as
    # octal `8.0.0.1`. That is precisely the two-parsers-disagree bypass this
    # module exists to close, reintroduced by a fall-through. Keeping
    # recognition total makes the escape structurally impossible rather than
    # patched case by case.
    if _looks_numeric_v4(host):
        if _DOTTED_QUAD.match(host):
            try:
                return _classify_v4(ipaddress.IPv4Address(host))
            except ValueError:
                # Right shape, not canonical: a leading zero (`010.0.0.1`) or
                # an octet out of range (`127.0.0.256`). Ambiguous, not a name.
                pass
        # Refused for the notation, not the range: see the module docstring.
        # Recognised, never decoded — an overflowing number (`4294967296`) is
        # still a literal here and so can never reach a resolver.
        return _refuse(ForbiddenReason.AMBIGUOUS_LITERAL)

    # Every remaining host has at least one part that is not a number in any
    # base, so no resolver can read it as an address: it is a name.
    return None


def all_allowed(addrs: Sequence[str]) -> AddressVerdict:
    """Allowed only if EVERY candidate is allowed; otherwise the FIRST
    forbidden verdict (any-forbidden-rejects, §14.2 / plan §6).

    A host whose DNS answer is `[93.184.216.34, 127.0.0.1]` is refused.
    There is no "prefer the public one" path: picking the allowed answer
    would let an attacker who controls the DNS response decide, per
    connection, which of the two the socket actually reaches — the
    rebinding shape this exists to stop.

    An empty candidate list is **forbidden**, not vacuously allowed, and
    this is the only place that decision is made — `.4` must not
    special-case an empty resolution anywhere else."""
    if not addrs:
        return _refuse(ForbiddenReason.NON_GLOBAL)
    for addr in addrs:
        verdict = classify_address(addr)
        if not verdict.allowed:
            return verdict
    return _ALLOWED
