"""Harness batch P-R3 (carry-forward R3) — the `crawl_config` list bounds
that `knowledge/crawl_config.py` enforces are STATED in the contract
(`docs/specs/phase2-contracts.md` §16.10) and pinned to the code, so
neither side can drift alone.

§14.9 froze the `crawl_config` shape with explicit ranges for `seed_urls`,
`sitemap_urls`, `max_pages`, `max_depth` and `schedule_hours` — each of
those has a route test in `test_crawl_config_validation.py`. Three bounds
the module enforced from day one were never written down anywhere but the
code: `_ALLOWED_PORTS_MAX` (with the 1..65535 range and de-duplication),
`_ALLOWED_DOMAINS_MAX` and `_PATH_RULES_MAX`. An operator reading the
contract could not predict those 422s, and a change to the constant would
have no test to fail. §16.10 records the bounds in §16.9's addendum style
(dated, documents what shipped, rewrites no frozen text).

Two kinds of test, deliberately paired:

* **Pin** (`test_contract_bounds_equal_the_code_constants`): parses the
  numbers out of §16.10 and asserts them equal to the module constants.
  This is the structural half — it fails if the contract line is missing,
  duplicated, or states a different number than the code.
* **Behaviour** (the `test_allowed_*` / `test_path_rules_*` tests): drives
  the real `POST .../knowledge/sources` route with the fake repository and
  asserts the bound is enforced fail-closed (refused, nothing stored, never
  trimmed) at exactly the contract's number, inclusive at both ends. These
  prove the pinned number is the number the route actually applies; a pin
  alone would happily agree with a constant nothing reads. They spell the
  bounds as LITERALS (`PORTS_MAX = 10`, ...) rather than reading the module
  constant: read from the constant, a test proves only "the route enforces
  whatever the constant is", and bumping the constant to 11 leaves it green
  — the mutation run that found this is in the RED commit history. With
  literals, contract, code and route test are three copies of one number
  and any one drifting fails a test.

The count for `allowed_ports` is taken **before** de-duplication — eleven
copies of `80` are eleven entries and are refused — and duplicates collapse
only after admission. `test_allowed_ports_duplicates_count_toward_the_bound`
is the test that discriminates that reading from "at most N distinct".

Offline: `FakeKnowledgeRepository`, no live Postgres, no network.
"""
from __future__ import annotations

import re
from pathlib import Path

from enterprise_support_agent.knowledge import crawl_config as crawl_config_module

from .test_crawl_config_validation import _app_and_repo, _config, _editor, _locs, _post

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "docs" / "specs" / "phase2-contracts.md"
SECTION_HEADING = "### 16.10 "

PORTS_RE = re.compile(
    r"`allowed_ports` holds at most (\d+) entries as submitted"
    r".*?each (\d+)\.\.(\d+); duplicates collapse"
)
DOMAINS_RE = re.compile(r"`allowed_domains` holds at most (\d+) hosts")
PATH_RULES_RE = re.compile(
    r"`path_rules\.allow` and `path_rules\.deny` each hold at most (\d+) rules"
)

# The contract's numbers, spelled here on purpose (see module docstring).
PORTS_MAX = 10
PORT_RANGE = (1, 65535)
DOMAINS_MAX = 50
PATH_RULES_MAX = 50


def _section_16_10() -> str:
    """§16.10's text, heading to end of file, whitespace-normalised so a
    wrapped sentence matches as one line. Scoped to the section on purpose:
    the contract has other "at most N" phrases (§12, §13) that must not be
    mistaken for these."""
    text = CONTRACT_PATH.read_text(encoding="utf-8")
    start = text.find(SECTION_HEADING)
    assert start != -1, (
        f"{CONTRACT_PATH.relative_to(REPO_ROOT)} has no `{SECTION_HEADING.strip()}` section — "
        "the crawl_config bounds the code enforces are not stated in the contract"
    )
    return " ".join(text[start:].split())


def test_contract_bounds_equal_the_code_constants() -> None:
    section = _section_16_10()

    ports = PORTS_RE.findall(section)
    assert len(ports) == 1, f"expected exactly one allowed_ports bound line in §16.10, found {ports!r}"
    (ports_max, port_lo, port_hi) = ports[0]
    assert int(ports_max) == PORTS_MAX == crawl_config_module._ALLOWED_PORTS_MAX
    assert (int(port_lo), int(port_hi)) == PORT_RANGE

    domains = DOMAINS_RE.findall(section)
    assert len(domains) == 1, f"expected exactly one allowed_domains bound line, found {domains!r}"
    assert int(domains[0]) == DOMAINS_MAX == crawl_config_module._ALLOWED_DOMAINS_MAX

    rules = PATH_RULES_RE.findall(section)
    assert len(rules) == 1, f"expected exactly one path_rules bound line, found {rules!r}"
    assert int(rules[0]) == PATH_RULES_MAX == crawl_config_module._PATH_RULES_MAX


def _ports(count: int, *, start: int = 8000) -> list[int]:
    return list(range(start, start + count))


def test_allowed_ports_above_the_bound_are_refused_not_trimmed() -> None:
    bound = PORTS_MAX
    app, repository = _app_and_repo()
    client = _editor(app)

    over = _post(client, _config(allowed_ports=_ports(bound + 1)))
    assert over.status_code == 422, over.text
    assert _locs(over) == [["body", "crawl_config", "allowed_ports"]]
    assert repository._sources == {}, "an over-long port list must not be accepted-and-trimmed"

    # Inclusive at the top.
    at_bound = _post(client, _config(allowed_ports=_ports(bound)))
    assert at_bound.status_code == 201, at_bound.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    assert stored["allowed_ports"] == _ports(bound)


def test_allowed_ports_duplicates_count_toward_the_bound() -> None:
    """The count is taken as submitted — before de-duplication. Eleven
    copies of one port are eleven entries and are refused; two copies of
    one port are admitted and collapse to one."""
    bound = PORTS_MAX
    app, repository = _app_and_repo()
    client = _editor(app)

    repeated = _post(client, _config(allowed_ports=[80] * (bound + 1)))
    assert repeated.status_code == 422, repeated.text
    assert _locs(repeated) == [["body", "crawl_config", "allowed_ports"]]
    assert repository._sources == {}

    collapsed = _post(client, _config(allowed_ports=[8080, 80, 8080, 443, 80]))
    assert collapsed.status_code == 201, collapsed.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    assert stored["allowed_ports"] == [8080, 80, 443], "duplicates collapse, first occurrence wins"


def test_allowed_ports_outside_1_to_65535_are_refused_at_their_index() -> None:
    app, repository = _app_and_repo()
    client = _editor(app)

    low, high = PORT_RANGE
    for bad in (low - 1, high + 1, -1):
        response = _post(client, _config(allowed_ports=[443, bad]))
        assert response.status_code == 422, f"port {bad}: {response.text}"
        assert _locs(response) == [["body", "crawl_config", "allowed_ports", 1]], response.text
    assert repository._sources == {}

    # Inclusive at both ends of the range.
    edges = _post(client, _config(allowed_ports=[low, high]))
    assert edges.status_code == 201, edges.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    assert stored["allowed_ports"] == [low, high]


def test_allowed_domains_above_the_bound_are_refused_not_trimmed() -> None:
    bound = DOMAINS_MAX
    app, repository = _app_and_repo()
    client = _editor(app)

    hosts = [f"h{n}.example.com" for n in range(bound + 1)]
    over = _post(client, _config(allowed_domains=hosts))
    assert over.status_code == 422, over.text
    assert _locs(over) == [["body", "crawl_config", "allowed_domains"]]
    assert repository._sources == {}, "an over-long domain list must not be accepted-and-trimmed"

    at_bound = _post(client, _config(allowed_domains=hosts[:bound]))
    assert at_bound.status_code == 201, at_bound.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    assert len(stored["allowed_domains"]) == bound  # type: ignore[arg-type]


def test_path_rules_above_the_bound_are_refused_per_list_not_trimmed() -> None:
    bound = PATH_RULES_MAX
    app, repository = _app_and_repo()
    client = _editor(app)

    rules = [f"/p{n}" for n in range(bound + 1)]
    for name in ("allow", "deny"):
        other = "deny" if name == "allow" else "allow"
        over = _post(client, _config(path_rules={name: rules, other: []}))
        assert over.status_code == 422, f"{name}: {over.text}"
        assert _locs(over) == [["body", "crawl_config", "path_rules", name]], over.text
    assert repository._sources == {}, "an over-long rule list must not be accepted-and-trimmed"

    # The bound is per list: N allow AND N deny together are admitted.
    at_bound = _post(client, _config(path_rules={"allow": rules[:bound], "deny": rules[:bound]}))
    assert at_bound.status_code == 201, at_bound.text
    stored = next(iter(repository._sources.values())).crawl_config
    assert stored is not None
    path_rules = stored["path_rules"]
    assert isinstance(path_rules, dict)
    assert len(path_rules["allow"]) == bound and len(path_rules["deny"]) == bound
