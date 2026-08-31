"""`crawl_config` validation — pure, no I/O (`docs/specs/
phase2-contracts.md` §16.1; shape frozen in §14.9, which stays the single
definition of the fields).

Frozen surface (subtask overview §4b):

    CRAWL_CONFIG_ERRORS: frozenset[str]     # closed set of validation codes

    @dataclass(frozen=True)
    class CrawlConfig:
        seed_urls: tuple[str, ...]          # 1..20, canonical (§14.6)
        sitemap_urls: tuple[str, ...]       # 0..5, canonical
        allowed_domains: tuple[str, ...]    # defaults to the seed hosts
        path_allow: tuple[str, ...]
        path_deny: tuple[str, ...]          # deny wins over allow
        max_pages: int                      # 1..max_pages_cap
        max_depth: int                      # 0..5
        allowed_ports: tuple[int, ...]
        schedule_enabled: bool
        schedule_hours: int                 # 24 or 168 — exactly

    def parse_crawl_config(raw, *, max_pages_cap) -> CrawlConfig
    def to_json(cfg) -> dict[str, object]
    def from_json(raw) -> CrawlConfig
    def is_path_allowed(cfg, path) -> bool

Three rules this module exists to hold, each of which has a named proof
in §16.8:

**Fail-closed, never clamped.** An out-of-range value raises. §14.10
records the reasoning for the same family of knobs: *"a clamped
`KNOWLEDGE_CRAWL_MAX_REDIRECTS=50` would silently run a 5-hop policy
while its operator believed otherwise."* A clamp returns success while
substituting a bound nobody chose, and nothing in the response says so.

**One URL authority.** Every seed and sitemap URL goes through
TASK-0014's `knowledge/url/canonical.py` and
`knowledge/url/address_policy.py`. This module writes no second opinion:
no `urlparse`, no IDNA table, no port parser, no percent-encoding pass.
TASK-0014 has 27 proofs behind that canonicaliser and a second
implementation here would be unproven and would drift. Refusal names the
offending entry's INDEX, because an operator pasting twenty URLs must not
have to guess which one failed.

Note what the address check can and cannot do synchronously:
`classify_host_literal` returns `None` for a host that is a NAME, and a
name's addresses are only knowable after DNS — which this module, being
pure, must not do. So this is the *literal* half of §14.2's admission,
and the resolved half stays where it already lives, on the fetch path
(`adapters/knowledge/safe_http_fetcher.py`). Admitting a name here is not
a second, more permissive opinion; it is the same opinion, deferred to
the only place that can hold it.

**No `Settings` import.** The `max_pages` ceiling arrives as
`max_pages_cap`, so the caller (`api/routes/knowledge.py`) owns the
config read and this module stays unit-testable with no environment.
TASK-0016 declares no setting of its own (§16.1).

`respect_robots` is deliberately NOT a field. A body carrying it is
refused rather than ignored: robots is unconditionally honoured (§14.7,
§14.9), and a caller who sends `respect_robots: false` and reads a 201
has been told something false.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass

from enterprise_support_agent.knowledge.url.address_policy import classify_host_literal
from enterprise_support_agent.knowledge.url.canonical import (
    CanonicalisationError,
    canonicalise,
)

__all__ = [
    "CRAWL_CONFIG_ERRORS",
    "CrawlConfig",
    "CrawlConfigError",
    "from_json",
    "is_path_allowed",
    "parse_crawl_config",
    "to_json",
]


class CrawlConfigErrorKind:
    """String constants, never `enum.Enum` — repo-wide discipline pinned
    by `tests/invariants`' `status_enums` category, same shape
    `address_policy.ForbiddenReason` documents for itself."""

    NOT_AN_OBJECT = "not_an_object"
    UNKNOWN_FIELD = "unknown_field"
    RESPECT_ROBOTS_NOT_A_FIELD = "respect_robots_not_a_field"
    MISSING_FIELD = "missing_field"
    WRONG_TYPE = "wrong_type"
    LIST_LENGTH = "list_length"
    OUT_OF_RANGE = "out_of_range"
    URL_NOT_CANONICALISABLE = "url_not_canonicalisable"
    URL_ADDRESS_REFUSED = "url_address_refused"


CRAWL_CONFIG_ERRORS: frozenset[str] = frozenset(
    {
        CrawlConfigErrorKind.NOT_AN_OBJECT,
        CrawlConfigErrorKind.UNKNOWN_FIELD,
        CrawlConfigErrorKind.RESPECT_ROBOTS_NOT_A_FIELD,
        CrawlConfigErrorKind.MISSING_FIELD,
        CrawlConfigErrorKind.WRONG_TYPE,
        CrawlConfigErrorKind.LIST_LENGTH,
        CrawlConfigErrorKind.OUT_OF_RANGE,
        CrawlConfigErrorKind.URL_NOT_CANONICALISABLE,
        CrawlConfigErrorKind.URL_ADDRESS_REFUSED,
    }
)


class CrawlConfigError(ValueError):
    """A refusal that names the exact field, and for a list the exact
    INDEX within it. `loc` is relative to the `crawl_config` object, so a
    route prefixes it with `("body", "crawl_config")` and the caller reads
    `("body","crawl_config","seed_urls",3)`."""

    def __init__(self, kind: str, loc: tuple[object, ...], message: str) -> None:
        if kind not in CRAWL_CONFIG_ERRORS:  # pragma: no cover - programming error
            raise ValueError(f"unknown CrawlConfigError kind: {kind!r}")
        self.kind = kind
        self.loc = loc
        super().__init__(message)


@dataclass(frozen=True)
class CrawlConfig:
    seed_urls: tuple[str, ...]
    sitemap_urls: tuple[str, ...]
    allowed_domains: tuple[str, ...]
    path_allow: tuple[str, ...]
    path_deny: tuple[str, ...]
    max_pages: int
    max_depth: int
    allowed_ports: tuple[int, ...]
    schedule_enabled: bool
    schedule_hours: int


# §14.9's exact key set. Anything outside it is refused rather than
# ignored — an ignored key is a setting the operator believes they set.
_KNOWN_FIELDS = frozenset(
    {
        "seed_urls",
        "sitemap_urls",
        "allowed_domains",
        "path_rules",
        "max_pages",
        "max_depth",
        "allowed_ports",
        "schedule_enabled",
        "schedule_hours",
    }
)

_SEED_URLS_MIN = 1
_SEED_URLS_MAX = 20
_SITEMAP_URLS_MAX = 5
_MAX_DEPTH_MAX = 5
_ALLOWED_DOMAINS_MAX = 50
_PATH_RULES_MAX = 50
_ALLOWED_PORTS_MAX = 10
_SCHEDULE_HOURS_VALUES = (24, 168)

# A glob-free rule is a path PREFIX; a rule containing any of these is
# matched with fnmatch. Both spellings exist because "/docs" reading as
# "everything under /docs" is what an operator means, while "/**/draft"
# needs a real pattern.
_GLOB_CHARS = "*?["


def _require_int(value: object, loc: tuple[object, ...], field: str) -> int:
    # `bool` is an `int` subclass in Python; accepting `True` as 1 for
    # max_pages would let a JSON `true` become a page ceiling.
    if isinstance(value, bool) or not isinstance(value, int):
        raise CrawlConfigError(
            CrawlConfigErrorKind.WRONG_TYPE, loc, f"{field} must be an integer"
        )
    return value


def _require_str_list(value: object, loc: tuple[object, ...], field: str) -> list[str]:
    if not isinstance(value, list):
        raise CrawlConfigError(
            CrawlConfigErrorKind.WRONG_TYPE, loc, f"{field} must be a list of strings"
        )
    out: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, str) or not entry.strip():
            raise CrawlConfigError(
                CrawlConfigErrorKind.WRONG_TYPE,
                (*loc, index),
                f"{field}[{index}] must be a non-empty string",
            )
        out.append(entry.strip())
    return out


def _host_of(canonical_url: str) -> str:
    """The host of an ALREADY canonical URL, brackets kept for IPv6.
    Deliberately a split rather than a parse: `canonicalise` has already
    decided what the authority is, and re-parsing here would be the
    second URL opinion this module refuses to have."""
    authority = canonical_url.split("://", 1)[1].split("/", 1)[0]
    if authority.startswith("["):
        return authority[: authority.index("]") + 1]
    return authority.split(":", 1)[0]


def _admit_urls(raw: list[str], loc: tuple[object, ...], field: str) -> tuple[str, ...]:
    """Canonicalise and admit each entry, refusing at ITS index."""
    admitted: list[str] = []
    for index, entry in enumerate(raw):
        try:
            canonical = canonicalise(entry)
        except CanonicalisationError as exc:
            raise CrawlConfigError(
                CrawlConfigErrorKind.URL_NOT_CANONICALISABLE,
                (*loc, index),
                f"{field}[{index}] is not a usable http(s) URL ({exc.kind})",
            ) from exc
        verdict = classify_host_literal(_host_of(canonical))
        if verdict is not None and not verdict.allowed:
            raise CrawlConfigError(
                CrawlConfigErrorKind.URL_ADDRESS_REFUSED,
                (*loc, index),
                f"{field}[{index}] names an address this service will not fetch "
                f"({verdict.reason})",
            )
        admitted.append(canonical)
    # Order-stable de-duplication AFTER canonicalisation: two spellings of
    # one page are one seed, and which spelling was typed first is the one
    # the operator sees echoed back.
    return tuple(dict.fromkeys(admitted))


def parse_crawl_config(raw: object, *, max_pages_cap: int) -> CrawlConfig:
    """Validate a request's `crawl_config` object, fail-closed.

    Raises `CrawlConfigError` naming the exact field (and index). Never
    clamps, never drops an unrecognised key, never substitutes a default
    for a required field. The three defaults it DOES apply are the ones
    §14.9 documents — `allowed_domains` falls back to the seed hosts,
    `sitemap_urls`/`path_rules`/`allowed_ports` to empty — and each is
    narrower than, or equal to, what the operator named.
    """
    if not isinstance(raw, dict):
        raise CrawlConfigError(
            CrawlConfigErrorKind.NOT_AN_OBJECT, (), "crawl_config must be an object"
        )

    if "respect_robots" in raw:
        # Refused, never ignored: §14.7 makes robots unconditional, and a
        # 201 in answer to `respect_robots: false` tells the operator they
        # turned off something that was never theirs to turn off.
        raise CrawlConfigError(
            CrawlConfigErrorKind.RESPECT_ROBOTS_NOT_A_FIELD,
            ("respect_robots",),
            "respect_robots is not a setting: robots.txt is always respected.",
        )
    for key in raw:
        if key not in _KNOWN_FIELDS:
            raise CrawlConfigError(
                CrawlConfigErrorKind.UNKNOWN_FIELD, (key,), f"{key} is not a crawl_config field"
            )

    for required in ("seed_urls", "max_pages", "max_depth", "schedule_enabled", "schedule_hours"):
        if required not in raw:
            raise CrawlConfigError(
                CrawlConfigErrorKind.MISSING_FIELD, (required,), f"{required} is required"
            )

    # --- seed_urls -------------------------------------------------------
    seeds_raw = _require_str_list(raw["seed_urls"], ("seed_urls",), "seed_urls")
    if not _SEED_URLS_MIN <= len(seeds_raw) <= _SEED_URLS_MAX:
        raise CrawlConfigError(
            CrawlConfigErrorKind.LIST_LENGTH,
            ("seed_urls",),
            f"seed_urls must hold between {_SEED_URLS_MIN} and {_SEED_URLS_MAX} URLs",
        )
    seed_urls = _admit_urls(seeds_raw, ("seed_urls",), "seed_urls")

    # --- sitemap_urls ----------------------------------------------------
    sitemaps_raw = _require_str_list(
        raw.get("sitemap_urls", []), ("sitemap_urls",), "sitemap_urls"
    )
    if len(sitemaps_raw) > _SITEMAP_URLS_MAX:
        raise CrawlConfigError(
            CrawlConfigErrorKind.LIST_LENGTH,
            ("sitemap_urls",),
            f"sitemap_urls must hold at most {_SITEMAP_URLS_MAX} URLs",
        )
    sitemap_urls = _admit_urls(sitemaps_raw, ("sitemap_urls",), "sitemap_urls")

    # --- allowed_domains -------------------------------------------------
    if "allowed_domains" in raw and raw["allowed_domains"]:
        domains_raw = _require_str_list(
            raw["allowed_domains"], ("allowed_domains",), "allowed_domains"
        )
        if len(domains_raw) > _ALLOWED_DOMAINS_MAX:
            raise CrawlConfigError(
                CrawlConfigErrorKind.LIST_LENGTH,
                ("allowed_domains",),
                f"allowed_domains must hold at most {_ALLOWED_DOMAINS_MAX} hosts",
            )
        allowed_domains = tuple(dict.fromkeys(d.lower() for d in domains_raw))
    else:
        # §14.9's documented default, computed AFTER canonicalisation so it
        # matches what the crawler will actually ask for. Never empty and
        # never a wildcard: an empty list admits nothing (a source that
        # refuses its own seeds) and a wildcard admits the whole web.
        allowed_domains = tuple(dict.fromkeys(_host_of(u) for u in seed_urls))

    # --- path_rules ------------------------------------------------------
    path_rules = raw.get("path_rules") or {}
    if not isinstance(path_rules, dict):
        raise CrawlConfigError(
            CrawlConfigErrorKind.WRONG_TYPE,
            ("path_rules",),
            "path_rules must be an object with `allow` and `deny` lists",
        )
    for key in path_rules:
        if key not in ("allow", "deny"):
            raise CrawlConfigError(
                CrawlConfigErrorKind.UNKNOWN_FIELD,
                ("path_rules", key),
                f"path_rules.{key} is not a path rule list",
            )
    path_allow = tuple(
        _require_str_list(path_rules.get("allow", []), ("path_rules", "allow"), "path_rules.allow")
    )
    path_deny = tuple(
        _require_str_list(path_rules.get("deny", []), ("path_rules", "deny"), "path_rules.deny")
    )
    for name, rules in (("allow", path_allow), ("deny", path_deny)):
        if len(rules) > _PATH_RULES_MAX:
            raise CrawlConfigError(
                CrawlConfigErrorKind.LIST_LENGTH,
                ("path_rules", name),
                f"path_rules.{name} must hold at most {_PATH_RULES_MAX} rules",
            )

    # --- max_pages / max_depth ------------------------------------------
    max_pages = _require_int(raw["max_pages"], ("max_pages",), "max_pages")
    if not 1 <= max_pages <= max_pages_cap:
        # REFUSED, not clamped (§14.10). Naming the cap in the message is
        # what lets the operator choose a legal value themselves.
        raise CrawlConfigError(
            CrawlConfigErrorKind.OUT_OF_RANGE,
            ("max_pages",),
            f"max_pages must be between 1 and {max_pages_cap}",
        )

    max_depth = _require_int(raw["max_depth"], ("max_depth",), "max_depth")
    if not 0 <= max_depth <= _MAX_DEPTH_MAX:
        raise CrawlConfigError(
            CrawlConfigErrorKind.OUT_OF_RANGE,
            ("max_depth",),
            f"max_depth must be between 0 and {_MAX_DEPTH_MAX}",
        )

    # --- allowed_ports ---------------------------------------------------
    ports_raw = raw.get("allowed_ports") or []
    if not isinstance(ports_raw, list):
        raise CrawlConfigError(
            CrawlConfigErrorKind.WRONG_TYPE, ("allowed_ports",), "allowed_ports must be a list"
        )
    if len(ports_raw) > _ALLOWED_PORTS_MAX:
        raise CrawlConfigError(
            CrawlConfigErrorKind.LIST_LENGTH,
            ("allowed_ports",),
            f"allowed_ports must hold at most {_ALLOWED_PORTS_MAX} ports",
        )
    ports: list[int] = []
    for index, entry in enumerate(ports_raw):
        port = _require_int(entry, ("allowed_ports", index), f"allowed_ports[{index}]")
        if not 1 <= port <= 65535:
            raise CrawlConfigError(
                CrawlConfigErrorKind.OUT_OF_RANGE,
                ("allowed_ports", index),
                f"allowed_ports[{index}] must be between 1 and 65535",
            )
        ports.append(port)
    allowed_ports = tuple(dict.fromkeys(ports))

    # --- schedule --------------------------------------------------------
    schedule_enabled = raw["schedule_enabled"]
    if not isinstance(schedule_enabled, bool):
        raise CrawlConfigError(
            CrawlConfigErrorKind.WRONG_TYPE,
            ("schedule_enabled",),
            "schedule_enabled must be true or false",
        )

    schedule_hours = _require_int(raw["schedule_hours"], ("schedule_hours",), "schedule_hours")
    if schedule_hours not in _SCHEDULE_HOURS_VALUES:
        # EXACTLY 24 or 168 — not a range, not a multiple of 24, and never
        # coerced to the nearest legal value.
        raise CrawlConfigError(
            CrawlConfigErrorKind.OUT_OF_RANGE,
            ("schedule_hours",),
            "schedule_hours must be exactly 24 or 168",
        )

    return CrawlConfig(
        seed_urls=seed_urls,
        sitemap_urls=sitemap_urls,
        allowed_domains=allowed_domains,
        path_allow=path_allow,
        path_deny=path_deny,
        max_pages=max_pages,
        max_depth=max_depth,
        allowed_ports=allowed_ports,
        schedule_enabled=schedule_enabled,
        schedule_hours=schedule_hours,
    )


def to_json(cfg: CrawlConfig) -> dict[str, object]:
    """§14.9's wire/`jsonb` shape. `path_allow`/`path_deny` are two
    dataclass fields but one wire object (`path_rules`), because §14.9
    froze the wire shape and TASK-0015's `url_crawl._policy_from` already
    reads the stored column under those keys."""
    return {
        "seed_urls": list(cfg.seed_urls),
        "sitemap_urls": list(cfg.sitemap_urls),
        "allowed_domains": list(cfg.allowed_domains),
        "path_rules": {"allow": list(cfg.path_allow), "deny": list(cfg.path_deny)},
        "max_pages": cfg.max_pages,
        "max_depth": cfg.max_depth,
        "allowed_ports": list(cfg.allowed_ports),
        "schedule_enabled": cfg.schedule_enabled,
        "schedule_hours": cfg.schedule_hours,
    }


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _as_str_tuple(value: object) -> tuple[str, ...]:
    return tuple(str(entry) for entry in _as_list(value))


def _as_int(value: object) -> int:
    """Narrowing for a value that came back out of `jsonb`, where the
    static type is `object` but the stored value passed
    `parse_crawl_config` on the way in. A non-numeric value here means the
    column was written by something other than this module, which is a
    programming error, not a request — hence 0 rather than a raise, which
    would turn a display read into a 500."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def from_json(raw: dict[str, object]) -> CrawlConfig:
    """Re-read a config this module already wrote. Deliberately NOT a
    second validation pass: the stored value passed `parse_crawl_config`
    when it was written, and re-validating it against a cap that has since
    been LOWERED would make an existing source unreadable rather than
    merely un-editable. The route re-parses on every write, which is where
    a changed cap must bite."""
    rules = raw.get("path_rules")
    rules_dict: dict[str, object] = rules if isinstance(rules, dict) else {}
    return CrawlConfig(
        seed_urls=_as_str_tuple(raw.get("seed_urls")),
        sitemap_urls=_as_str_tuple(raw.get("sitemap_urls")),
        allowed_domains=_as_str_tuple(raw.get("allowed_domains")),
        path_allow=_as_str_tuple(rules_dict.get("allow")),
        path_deny=_as_str_tuple(rules_dict.get("deny")),
        max_pages=_as_int(raw.get("max_pages")),
        max_depth=_as_int(raw.get("max_depth")),
        allowed_ports=tuple(_as_int(p) for p in _as_list(raw.get("allowed_ports"))),
        schedule_enabled=bool(raw.get("schedule_enabled")),
        schedule_hours=_as_int(raw.get("schedule_hours")),
    )


def _matches(rule: str, path: str) -> bool:
    if any(ch in rule for ch in _GLOB_CHARS):
        return fnmatch.fnmatchcase(path, rule)
    return path == rule or path.startswith(rule if rule.endswith("/") else rule + "/")


def is_path_allowed(cfg: CrawlConfig, path: str) -> bool:
    """The ONE path-rule decision, shared by `.4`'s form preview and any
    future crawler, so the preview a person reads and the rule a crawl
    obeys cannot diverge.

    **Deny is checked first and wins**, even when an allow rule also
    matches: precedence resolved the permissive way is how an excluded
    section of a site gets crawled anyway. An empty allow list means "no
    allow restriction", so the deny list alone decides.
    """
    if any(_matches(rule, path) for rule in cfg.path_deny):
        return False
    if not cfg.path_allow:
        return True
    return any(_matches(rule, path) for rule in cfg.path_allow)
