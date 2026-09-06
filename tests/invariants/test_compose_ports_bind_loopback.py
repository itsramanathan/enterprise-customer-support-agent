"""TASK-0007 (P2-034): docker-compose.yml's `ports:` entries must each name an
explicit host interface, defaulting to loopback.

The defect (.harness/tasks/TASK-0007.analysis.yaml): `"${POSTGRES_PORT:-5432}:5432"`
has no host interface, so Docker falls back to its own default and binds
0.0.0.0 — every device on the developer's network can reach the dev database
and cache using the dev credentials committed to this repo. Nothing in the
test suite read a `ports:` entry's host interface before this module; only
the host PORT half was ever inspected (see
tests/invariants/test_e2e_fixture_disposal.py's
test_the_default_dsn_tracks_the_compose_port_variable).

The class, not the instance: any published port (present or future service)
that omits the host interface widens exposure silently. So this module
discovers every `ports:` entry under every service, asserting that discovery
is non-empty FIRST (a guard whose discovery silently returns nothing would
pass vacuously), then requires each entry to name a host-interface bind
variable whose default renders to 127.0.0.1. A future fifth service with a
bare `"${FOO_PORT:-1234}:1234"` publish is caught by the same test, not a
fifth hand-written assertion.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
ENV_EXAMPLE_FILE = REPO_ROOT / ".env.example"

# Matches a top-level service name under `services:` (2-space indent, e.g.
# "  postgres:"). Matched positionally, not via YAML parsing — same approach
# test_e2e_fixture_disposal.py's siblings use for docker-compose.yml (see
# tests/invariants/test_database_resolver_parity.py), so this module adds no
# new YAML dependency.
_SERVICE_RE = re.compile(r"^  (\w+):\s*$")
_PORTS_KEY_RE = re.compile(r"^    ports:\s*$")
_PORT_ENTRY_RE = re.compile(r'^\s*-\s*"([^"]+)"\s*$')

# `"${BIND_VAR:-default}:${PORT_VAR:-portdefault}:containerport"` — the
# shape this fix requires: an explicit host-interface variable ahead of the
# port variable.
_WITH_INTERFACE_RE = re.compile(
    r"^\$\{(?P<bind_var>\w+):-(?P<bind_default>[^}]+)\}"
    r":\$\{(?P<port_var>\w+):-(?P<port_default>\d+)\}"
    r":(?P<container_port>\d+)$"
)


def _discover_port_entries() -> list[tuple[str, str]]:
    """Return (service_name, raw_port_string) for every entry under every
    service's `ports:` block in docker-compose.yml, in file order."""
    lines = COMPOSE_FILE.read_text(encoding="utf-8").splitlines()
    entries: list[tuple[str, str]] = []
    current_service: str | None = None
    in_ports_block = False
    for line in lines:
        service_match = _SERVICE_RE.match(line)
        if service_match:
            current_service = service_match.group(1)
            in_ports_block = False
            continue
        if _PORTS_KEY_RE.match(line):
            in_ports_block = True
            continue
        if in_ports_block:
            entry_match = _PORT_ENTRY_RE.match(line)
            if entry_match:
                assert current_service is not None
                entries.append((current_service, entry_match.group(1)))
                continue
            # Any other line (blank, next key, dedent) ends this block.
            in_ports_block = False
    return entries


def test_discovery_finds_every_published_port_entry() -> None:
    """Assert discovery is non-empty and covers all four current services
    BEFORE any test below concludes "every entry is compliant" — a guard
    whose discovery silently returns nothing passes vacuously and is
    indistinguishable from a real pass in a summary.

    structural-only: parses docker-compose.yml's own text; there is no
    runtime behaviour to observe for "how many `ports:` entries exist in a
    source file"."""
    entries = _discover_port_entries()
    assert entries, f"No `ports:` entries discovered in {COMPOSE_FILE} — the checks below would pass vacuously."

    services_found = {service for service, _ in entries}
    expected = {"postgres", "redis", "app", "frontend"}
    missing = expected - services_found
    assert not missing, (
        f"Expected published ports for {sorted(expected)}, found {sorted(services_found)}; "
        f"missing {sorted(missing)}. Either a service's `ports:` entry was removed, or this "
        "module's discovery no longer matches docker-compose.yml's shape."
    )


def test_every_published_port_names_a_host_interface_defaulting_to_loopback() -> None:
    """Every discovered `ports:` entry must name an explicit host-interface
    bind variable, and that variable's default must render to 127.0.0.1 —
    a lan-peer must not reach postgres, redis, the api, or the frontend by
    default (TASK-0007.risk.yaml, compose-published-ports, lan-peer /
    illegal_transitions).

    An entry with no host interface (`"${PORT_VAR:-N}:N"`, the pre-fix
    shape) fails here rather than being silently accepted, and an entry
    whose interface variable defaults to anything other than 127.0.0.1
    (e.g. 0.0.0.0) fails here too — both are the exact "invariant passes on
    an interface-less publish" illegal transition the risk record names.

    structural-only: parses docker-compose.yml's own text — the same class
    of source-shape check as this module's sibling tests in
    test_e2e_fixture_disposal.py."""
    entries = _discover_port_entries()
    assert entries, "No `ports:` entries discovered — see test_discovery_finds_every_published_port_entry."

    offenders: list[str] = []
    for service, raw in entries:
        match = _WITH_INTERFACE_RE.match(raw)
        if match is None:
            offenders.append(
                f"{service}: {raw!r} names no explicit host interface "
                "(expected \"${BIND_VAR:-default}:${PORT_VAR:-port}:container\")"
            )
            continue
        bind_default = match.group("bind_default")
        if bind_default != "127.0.0.1":
            offenders.append(
                f"{service}: {raw!r} defaults its host interface to {bind_default!r}, not "
                "'127.0.0.1' — a lan-peer would reach this service with no configuration"
            )

    assert not offenders, (
        "docker-compose.yml publishes port(s) without a loopback-defaulting host interface:\n  "
        + "\n  ".join(offenders)
    )


def test_env_example_documents_the_four_bind_variables() -> None:
    """The operator-opt-in bind variables must be documented in .env.example
    as an explicit decision (TASK-0007.risk.yaml, compose-published-ports,
    operator-opt-in) — a variable that only exists inside docker-compose.yml
    is not something an operator can discover without reading the compose
    file directly.

    structural-only: source-presence check on .env.example's own text."""
    source = ENV_EXAMPLE_FILE.read_text(encoding="utf-8")
    for bind_var in ("POSTGRES_BIND", "REDIS_BIND", "APP_BIND", "FRONTEND_BIND"):
        assert bind_var in source, (
            f"{ENV_EXAMPLE_FILE.relative_to(REPO_ROOT)} does not document {bind_var} — an "
            "operator has no documented way to discover or deliberately widen this bind."
        )
