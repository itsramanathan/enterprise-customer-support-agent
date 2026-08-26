"""Universal guard: every browser-spec agent creation goes through the
owning fixture, and that fixture disposes of what it creates.

The defect this closes is not "one spec forgot to clean up" — it is that
nothing in the repository could tell you whether a spec cleaned up. During
the Phase 2 handoff the dev database held 2002 agents and six of ten specs
failed; a `docker compose down -v` returned the suite to 10/10, which is how
the cause was identified (docs/phase2-plan.md, addendum A).

That growth is the unintended cost of a correct earlier fix. Specs were
moved off the mutable seeded row and onto agents they create themselves,
which closed a real non-reproducibility defect. Nobody added disposal, so
the pollution moved from "one shared row everyone mutates" to "unbounded
growth". Owning a fixture means creating AND destroying it.

Enumerating from the filesystem rather than from a hand-kept list is the
point: a spec file added next month is covered the day it lands, without
anyone remembering to register it. The two creation paths that leaked at
HEAD 8e864c5 are exactly the ones a hand-kept list would have missed — the
shared `createAgent` helper, and an inline creation in
config-versioning.spec.ts that bypassed the helper entirely.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E_ROOT = REPO_ROOT / "e2e"
SPEC_ROOT = E2E_ROOT / "tests"

# The single module allowed to drive the agent-creation UI. Everything else
# asks it for an agent and lets it handle disposal.
FIXTURE_MODULE = E2E_ROOT / "fixtures.ts"

# The UI affordances that create an agent. Matching on the selectors rather
# than on a helper's name is deliberate: renaming `createAgent` must not
# make a spec invisible to this guard, and an inline `getByLabel("New agent
# name")` is precisely the escape that leaked in the first place.
CREATION_MARKERS = (
    re.compile(r'getByLabel\(\s*["\']New agent name["\']'),
    re.compile(r'name:\s*["\']Create agent["\']'),
)


def _spec_files() -> list[Path]:
    return sorted(SPEC_ROOT.glob("*.spec.ts"))


def test_discovery_finds_browser_specs() -> None:
    """Assert the enumeration is non-empty BEFORE any test below concludes
    "no violations". A guard whose discovery silently returns nothing passes
    vacuously and is indistinguishable from a real pass in a summary."""
    specs = _spec_files()
    assert specs, f"No browser specs discovered under {SPEC_ROOT} — the guard below would pass vacuously."
    assert len(specs) >= 5, f"Only {len(specs)} spec(s) discovered under {SPEC_ROOT}; expected the full suite."


def test_no_spec_creates_an_agent_outside_the_owning_fixture() -> None:
    """The class-level fix. Any file that can create an agent must also be a
    file that disposes of one; `fixtures.ts` is the only such file."""
    offenders: list[str] = []
    for spec in _spec_files() + [SPEC_ROOT / "helpers.ts"]:
        if not spec.exists():
            continue
        source = spec.read_text(encoding="utf-8")
        for line_number, line in enumerate(source.splitlines(), start=1):
            if any(marker.search(line) for marker in CREATION_MARKERS):
                offenders.append(f"{spec.relative_to(REPO_ROOT)}:{line_number}: {line.strip()}")

    assert not offenders, (
        "Agent creation outside "
        f"{FIXTURE_MODULE.relative_to(REPO_ROOT)} — these paths create agents nothing will "
        "dispose of:\n  " + "\n  ".join(offenders)
    )


def test_the_owning_fixture_exists_and_registers_disposal() -> None:
    """`fixtures.ts` must extend Playwright's `test` (so disposal is
    fixture-scoped and runs even when a test fails mid-way) and must delete
    the ids it owns.

    Ownership, not a before/after diff: playwright.config.ts sets
    `fullyParallel: true`, so several workers hold agents in the same
    database at once. A teardown that deleted "everything that appeared
    while I ran" would delete another worker's in-flight agent and produce a
    failure with no relationship to the code under test."""
    assert FIXTURE_MODULE.exists(), (
        f"{FIXTURE_MODULE.relative_to(REPO_ROOT)} does not exist — there is no fixture to own "
        "agent lifetime, so nothing disposes of what the specs create."
    )
    source = FIXTURE_MODULE.read_text(encoding="utf-8")
    assert "test.extend" in source, (
        "fixtures.ts must build its `test` via `test.extend(...)` so disposal is fixture-scoped "
        "and still runs when a test fails part-way through."
    )
    assert "DELETE FROM agents" in source, (
        "fixtures.ts must actually delete the agents it created (there is no product DELETE "
        "route by design — teardown is test infrastructure and talks to Postgres directly)."
    )


def test_the_fixture_refuses_to_delete_the_seeded_agents() -> None:
    """A hard guard, required by the repository owner: teardown must never be
    able to remove the seeded rows. Those two ids are the workspace/tenancy
    fixtures the whole suite is anchored to (helpers.ts SEEDED_AGENT_ID /
    OTHER_AGENT_ID); deleting them turns every later run into a mystery
    failure and requires a reseed to recover."""
    assert FIXTURE_MODULE.exists(), f"{FIXTURE_MODULE.relative_to(REPO_ROOT)} does not exist."
    source = FIXTURE_MODULE.read_text(encoding="utf-8")
    for seeded_id in (
        "00000000-0000-0000-0000-000000000002",
        "00000000-0000-0000-0000-000000000004",
    ):
        assert seeded_id in source, (
            f"fixtures.ts does not name the seeded agent {seeded_id}, so nothing stops teardown "
            "from deleting it."
        )


def test_a_preflight_refuses_to_run_the_suite_without_a_reachable_database() -> None:
    """Failing loudly during teardown is necessary but not sufficient: by the
    time teardown discovers it cannot reach Postgres, the agent already
    exists and is already orphaned. Every test in the run leaks one row
    before anyone is told.

    So the suite must check reachability BEFORE the first test creates
    anything — `globalSetup` in playwright.config.ts — turning
    leak-then-complain into refuse-to-start. Verified against the real
    failure mode: running with no DSN configured leaked one agent per test
    and only then reported the error.
    """
    config = (E2E_ROOT / "playwright.config.ts").read_text(encoding="utf-8")
    assert "globalSetup" in config, (
        "playwright.config.ts declares no globalSetup, so nothing verifies the database is "
        "reachable before specs start creating agents that teardown will not be able to delete."
    )

    preflight = E2E_ROOT / "global-setup.ts"
    assert preflight.exists(), f"{preflight.relative_to(REPO_ROOT)} does not exist."
    source = preflight.read_text(encoding="utf-8")
    assert "Client" in source and "connect" in source, (
        "global-setup.ts must actually open a connection — asserting the variable is merely set "
        "would pass against a DSN pointing at the wrong database, which is the exact failure "
        "seen on this machine (host port 5432 holds an unrelated Postgres with no support_agent "
        "role)."
    )


def test_the_default_dsn_tracks_the_compose_port_variable() -> None:
    """`docker-compose.yml` publishes Postgres as `${POSTGRES_PORT:-5432}:5432`.
    A developer who sets POSTGRES_PORT to bring the stack up on a non-default
    port should not additionally have to discover that a second, differently
    named variable governs whether e2e teardown works."""
    source = (E2E_ROOT / "fixtures.ts").read_text(encoding="utf-8")
    assert "POSTGRES_PORT" in source, (
        "fixtures.ts's default DSN ignores POSTGRES_PORT, the variable docker-compose.yml "
        "itself interpolates, so the default silently points at the wrong host port whenever "
        "the stack is published anywhere but 5432."
    )


def test_the_suite_reads_the_same_env_file_docker_compose_does() -> None:
    """The preflight above is only an improvement if the suite can find the
    database on its own. It could not: adding the preflight made
    INV-QA-0002's proof command (`cd e2e && npx playwright test`, run with no
    environment) fail at HEAD, because the host port this machine publishes
    Postgres on lived nowhere except one developer's exported shell variable.

    `docker-compose.yml` interpolates `${POSTGRES_PORT:-5432}` from the
    repo-root `.env`, which is the designed single source of truth for
    exactly this. Loading that same file here means one file configures both
    the stack and the suite that talks to it, and the bare proof command
    works again.
    """
    config = (E2E_ROOT / "playwright.config.ts").read_text(encoding="utf-8")

    # Assert on the repo-root path literal, not the bare substring ".env" —
    # that one is satisfied by any `process.env.ANYTHING` already in the file,
    # which is how the first version of this assertion passed without the
    # property holding at all.
    assert '"../.env"' in config or "'../.env'" in config, (
        "playwright.config.ts does not load the repo-root .env, so the suite cannot discover "
        "the host port docker-compose published Postgres on, and the invariant's proof command "
        "fails in any shell that has not exported POSTGRES_PORT by hand."
    )
