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
    vacuously and is indistinguishable from a real pass in a summary.

    structural-only: this module's own guarantees are almost entirely
    about the SHAPE of TypeScript source (does a spec import a seed
    constant, does fixtures.ts build names with a RUN_ID prefix, does
    global-teardown.ts's DELETE exclude protected ids) — Python cannot
    "call" TypeScript as behaviour without actually running Playwright,
    which the real e2e suite already does at runtime
    (e2e/tests/fixture-disposal.spec.ts, e2e/tests/seed-dependence.spec.ts
    — both landed in fix 11, both exercise the exact guarantees this
    module checks statically: disposal actually fires, the run namespace
    actually prefixes real agent names, requiresSeed actually throws on a
    real mismatch, the sweep actually recovers a real leaked row).
    test_playwright_config_actually_applies_postgres_port_from_dotenv
    below (fix 12) IS a Python-side test that spawns a real Playwright
    run via `subprocess` and is correctly NOT classified structural — the
    tests marked structural-only in this module are the ones a real
    Playwright invocation is not a proportionate way to prove (e.g. "is
    the ID literally present as a substring", "is a keyword absent from
    source"). (fix 12b)"""
    specs = _spec_files()
    assert specs, f"No browser specs discovered under {SPEC_ROOT} — the guard below would pass vacuously."
    assert len(specs) >= 5, f"Only {len(specs)} spec(s) discovered under {SPEC_ROOT}; expected the full suite."


def test_no_spec_creates_an_agent_outside_the_owning_fixture() -> None:
    """The class-level fix. Any file that can create an agent must also be a
    file that disposes of one; `fixtures.ts` is the only such file.

    structural-only: see test_discovery_finds_browser_specs's docstring
    above."""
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
    failure with no relationship to the code under test.

    Supporting evidence (fix 12, docs/harness-fixes/12-behaviour-tests.md):
    the real runtime proof that disposal actually fires — a created agent
    exists while its owning test runs and is gone once that test has ended
    — is `e2e/tests/fixture-disposal.spec.ts`'s serial spec, added in fix
    11. This string check stays as a fast, source-level guard that the
    MECHANISM (`test.extend`, a real `DELETE`) is present at all; the spec
    is what actually exercises it end to end.

    structural-only: same reason, fix 12b — no Python-side behavioural call
    exists for a TypeScript-source presence check."""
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
    failure and requires a reseed to recover.

    Supporting evidence (fix 12): the runtime proof that both this fixture's
    per-test disposal (fix 07's `disposeOwnedAgents`) and fix 11's global
    sweep (`sweepRunNamespace`) genuinely exclude these ids at the SQL
    level, not merely name them in source, is exercised every real e2e run
    (both filter via `id <> ALL($n)` before executing) — no synthetic test
    deliberately tries to delete a seeded row and asserts it survives,
    since doing that against the real seeded rows would itself risk
    corrupting the fixture the whole suite depends on.

    structural-only: same reason, fix 12b."""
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

    structural-only: a genuine behavioural sibling for this exact
    guarantee already lives in this same module —
    `test_playwright_config_actually_applies_postgres_port_from_dotenv`'s
    negative leg actually triggers `global-setup.ts`'s preflight against
    an unreachable DSN and asserts the real refusal — but its name shares
    no "subject token" with this one under the coarse token heuristic, so
    it is named here explicitly rather than relying on that heuristic to
    find it. (fix 12b)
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
    named variable governs whether e2e teardown works.

    structural-only: the real cross-language runtime proof of this exact
    property already exists — tests/invariants/test_database_resolver_parity.py
    regex-parses fixtures.ts's `DEFAULT_DATABASE_URL` template AND calls the
    Python side's `render_compose_database_url()` with a real POSTGRES_PORT
    value, then asserts the two agree — a genuine cross-language behavioural
    check, not a keyword search. It lives in that module (a distinct
    guarantee: cross-language DSN PARITY, not "is fixtures.ts's own default
    DSN aware of POSTGRES_PORT") rather than this one, so there is no
    same-module runtime path to pair this particular assertion with without
    duplicating that proof here.
    """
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

    structural-only: a genuine behavioural sibling for this exact
    guarantee already lives in this same module —
    `test_playwright_config_actually_applies_postgres_port_from_dotenv`
    (added in fix 12) — but the two names share no "subject token" under
    the coarse token heuristic (fix 12b), so it is named here explicitly.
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
    # Kept as SUPPORTING evidence (fix 12,
    # docs/harness-fixes/12-behaviour-tests.md) — the behavioural sibling
    # below actually runs Playwright and proves the .env value is
    # CONSUMED, not merely that the string `"../.env"` is present in the
    # config source.


def test_playwright_config_actually_applies_postgres_port_from_dotenv(tmp_path: Path) -> None:
    """The behavioural sibling to
    `test_the_suite_reads_the_same_env_file_docker_compose_does` above —
    fix 12's own named example of the class this fix closes (a string
    check proves the loadEnv CALL exists in source, never that its VALUE
    reaches anything at runtime).

    Builds a shadow `e2e/` directory (every top-level entry symlinked to
    the real one, so config/fixtures/tests are exactly what ships — only
    `../.env`, one level up, is a temp file THIS test controls) and runs
    one real, fast spec through Playwright twice: once with a
    `POSTGRES_PORT` nothing listens on (`1`; unprivileged localhost
    connections there fail immediately, not by timeout) and once with the
    real compose port. `global-setup.ts`'s preflight error message embeds
    the resolved host:port it tried to reach — a distinguishing value
    appearing THERE, not just in the .env file, is the "the value was
    actually consumed" proof; the JSON reporter's own `--list
    --reporter=json` output (the design doc's original suggestion) does
    NOT expose `use.baseURL` or any resolved DSN field in this Playwright
    version (1.62.1) — verified empirically before writing this, not
    assumed from the design doc.

    The negative leg needs no infra (port 1 never has a listener); the
    positive leg needs the real compose Postgres reachable — SKIPPED-
    BLOCKING (not a hard failure) when it isn't, the same convention
    `tests/api/conftest.py`'s `_skip_blocking` uses, so this stays in the
    offline-first `tests/invariants/` suite honestly rather than either
    lying about coverage (`@pytest.mark.skip`) or breaking offline-first
    with a hard failure. It asserts only on `global-setup.ts`'s own
    preflight success line — not the whole spec's exit code — so it needs
    Postgres reachable, not the frontend or a real browser session."""
    import os
    import shutil
    import subprocess
    import tempfile

    import pytest

    def _run_one_spec(env_overrides: dict[str, str]) -> tuple[int, str]:
        # dir=tmp_path: this tree becomes a subprocess cwd, and TMPDIR can be
        # the checkout itself (batch integration R-K).
        with tempfile.TemporaryDirectory(dir=tmp_path) as tmp:
            shadow_e2e = Path(tmp) / "e2e"
            shadow_e2e.mkdir()
            for entry in E2E_ROOT.iterdir():
                if entry.name in ("playwright-report", "test-results"):
                    continue  # generated output dirs, not part of the config surface
                (shadow_e2e / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
            (Path(tmp) / ".env").write_text(
                "\n".join(f"{k}={v}" for k, v in env_overrides.items()) + "\n", encoding="utf-8"
            )
            npx = shutil.which("npx") or "npx"
            # EXPLICIT env, built by subtraction from os.environ. The whole
            # point of the temp `.env` above is that ITS value is what
            # reaches playwright.config.ts's loadEnv — and dotenv does not
            # override a variable that is already set in the process
            # environment. An inherited (exported) POSTGRES_PORT therefore
            # silently defeats the negative leg below: the preflight would
            # connect to the real database and the "port 1" assertion would
            # fail for a reason that has nothing to do with the invariant.
            # The DSN overrides are stripped for the same reason — either of
            # them outranks POSTGRES_PORT in the resolution order. Subtraction
            # rather than a fresh dict: the subprocess still needs PATH to
            # find npx and HOME for the npm/playwright caches.
            child_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("POSTGRES_PORT", "DATABASE_URL", "E2E_DATABASE_URL")
            }
            proc = subprocess.run(
                [npx, "playwright", "test", "--grep", "unauthenticated /agents redirects"],
                cwd=shadow_e2e,
                capture_output=True,
                text=True,
                env=child_env,
                timeout=60,
            )
            return proc.returncode, proc.stdout + proc.stderr

    # Negative: a POSTGRES_PORT nothing listens on must produce a preflight
    # failure NAMING that exact port — proof the temp .env's value flowed
    # through loadEnv -> fixtures.databaseUrl() -> global-setup.ts, not a
    # coincidental unrelated failure.
    wrong_rc, wrong_out = _run_one_spec({"POSTGRES_PORT": "1"})
    assert wrong_rc != 0, "a POSTGRES_PORT nothing listens on should fail the preflight, not pass"
    assert "localhost:1/" in wrong_out, (
        f".env's POSTGRES_PORT=1 was not reflected in the preflight's own error message — "
        f".env may not actually be reaching playwright.config.ts's loadEnv call. Output tail:\n"
        f"{wrong_out[-800:]}"
    )

    # Positive: the real compose port must let the preflight connect —
    # asserted on global-setup.ts's own success line, not the spec's exit
    # code, so this only needs Postgres reachable (not frontend/a browser
    # session actually completing the spec).
    # Resolved through `Settings`, the one authoritative path — same reasoning
    # as test_e2e_environment_identity.py's REAL_PORT (TASK-0013 endgame FIX 1).
    from enterprise_support_agent.api.config import Settings

    real_port = str(Settings().postgres_port)
    _ok_rc, ok_out = _run_one_spec({"POSTGRES_PORT": real_port})
    if f"e2e preflight: connected to localhost:{real_port}/" not in ok_out:
        pytest.skip(
            f"SKIPPED-BLOCKING: compose Postgres unreachable at localhost:{real_port} — run "
            "`docker compose up -d --build` and retry; this is not a pass, it is an unproven "
            f"infra claim. Output tail:\n{ok_out[-800:]}"
        )


# --------------------------------------------------------------------------
# Fix 11 (docs/harness-fixes/11-browser-state-ownership.md) — every browser
# run owns its state, and seed dependence is declared, not assumed.
# --------------------------------------------------------------------------

# An actual IMPORT of a seed constant means "this spec depends on a seeded
# row's current state" — matched against `import { ... } from` specifier
# lists specifically, not the whole file, so a comment merely NAMING a seed
# constant (e.g. explaining why a spec does NOT use it — see
# config-versioning.spec.ts) is not a false positive.
_SEED_CONSTANT_IMPORT_RE = re.compile(
    r"import\s*\{[^}]*\b(?:SEEDED_AGENT_ID|OTHER_AGENT_ID|SEEDED_AGENT_NAME)\b[^}]*\}\s*from",
)


def test_every_spec_that_imports_a_seed_constant_declares_requires_seed() -> None:
    """A spec that reads a seeded row's id/name without declaring `test.use({
    requiresSeed: [...] })` fails somewhere inside the test body with an
    unrelated-looking error the moment the seed drifts (renamed, archived,
    deleted) — or worse, passes vacuously. Declaring the dependence moves
    the failure to the fixture, with a message naming the seed.

    structural-only: see test_discovery_finds_browser_specs's docstring
    above — the real runtime proof that a declared requiresSeed mismatch
    actually throws is
    e2e/tests/seed-dependence.spec.ts's own dedicated tests (fix 11)."""
    offenders: list[str] = []
    for spec in _spec_files():
        source = spec.read_text(encoding="utf-8")
        if not _SEED_CONSTANT_IMPORT_RE.search(source):
            continue
        if "requiresSeed" not in source:
            offenders.append(spec.relative_to(REPO_ROOT).as_posix())

    assert not offenders, (
        "spec(s) reference a seed constant (SEEDED_AGENT_ID / OTHER_AGENT_ID / "
        "SEEDED_AGENT_NAME) without declaring `test.use({ requiresSeed: [...] })`:\n  "
        + "\n  ".join(offenders)
    )


def test_the_fixture_names_agents_within_a_run_namespace() -> None:
    """Every agent the `agents` fixture creates must be named
    `e2e-${RUN_ID}-<local>` — a per-run namespace lets teardown scope its
    DELETE to exactly the rows THIS run created, never another concurrent
    run's in-flight agent (see the fullyParallel note already in
    fixtures.ts).

    structural-only: see test_discovery_finds_browser_specs's docstring
    above — e2e/tests/seed-dependence.spec.ts's namespace test creates a
    real agent and asserts its actual name starts with `e2e-<runId>-`."""
    assert FIXTURE_MODULE.exists(), f"{FIXTURE_MODULE.relative_to(REPO_ROOT)} does not exist."
    source = FIXTURE_MODULE.read_text(encoding="utf-8")
    assert "RUN_ID" in source, (
        "fixtures.ts declares no RUN_ID — there is no per-run namespace for created agents, so "
        "a global sweep cannot distinguish this run's rows from a concurrent run's."
    )
    assert re.search(r"e2e-\$\{[^}]*\}-", source), (
        "fixtures.ts does not build agent names as `e2e-${RUN_ID}-<local>` — the run namespace "
        "must be a literal, greppable prefix on every created agent's name, not merely tracked "
        "in memory."
    )


def test_no_spec_hardcodes_a_run_namespaced_literal_name() -> None:
    """Specs must go through `agents.name(local)` / `agents.create(local)` for
    the run-namespace prefix — a spec that hand-writes an `e2e-...-` literal
    would bypass the single source of truth for what "this run's agents"
    means, defeating the sweep.

    structural-only: a source-hygiene guard with no runtime counterpart —
    there is no "correct" behaviour to observe for the ABSENCE of a
    hand-written literal, only its absence in source."""
    offenders: list[str] = []
    for spec in _spec_files():
        source = spec.read_text(encoding="utf-8")
        for line_number, line in enumerate(source.splitlines(), start=1):
            if re.search(r'["\']e2e-[0-9a-fA-F]', line):
                offenders.append(f"{spec.relative_to(REPO_ROOT)}:{line_number}: {line.strip()}")

    assert not offenders, (
        "spec(s) hand-write a run-namespaced agent name literal instead of using "
        "agents.name(local)/agents.create(local):\n  " + "\n  ".join(offenders)
    )


def test_global_teardown_exists_and_is_wired() -> None:
    """A killed run never reaches a spec's own teardown; only a process-level
    globalTeardown, wired into playwright.config.ts, can sweep what that run
    leaked the next time anything runs Playwright in this repo.

    structural-only: see test_discovery_finds_browser_specs's docstring
    above — e2e/tests/seed-dependence.spec.ts's sweep test actually calls
    `sweepRunNamespace` and asserts a real leaked row is recovered."""
    config = (E2E_ROOT / "playwright.config.ts").read_text(encoding="utf-8")
    assert "globalTeardown" in config, (
        "playwright.config.ts declares no globalTeardown — an interrupted run's leaked agents "
        "are never recovered until someone notices and prunes them by hand."
    )

    teardown = E2E_ROOT / "global-teardown.ts"
    assert teardown.exists(), f"{teardown.relative_to(REPO_ROOT)} does not exist."


def test_global_teardown_scopes_its_sweep_to_this_run_and_excludes_protected_ids() -> None:
    """The sweep must delete `agents WHERE name LIKE 'e2e-${RUN_ID}-%'` (this
    run's namespace only — never a blanket `e2e-%`, which would delete a
    concurrent run's in-flight agents) and must exclude the protected seeded
    ids the same way fixtures.ts's own per-test disposal does.

    structural-only: same reason as
    test_global_teardown_exists_and_is_wired above."""
    teardown = E2E_ROOT / "global-teardown.ts"
    assert teardown.exists(), f"{teardown.relative_to(REPO_ROOT)} does not exist."
    source = teardown.read_text(encoding="utf-8")

    assert "DELETE FROM agents" in source, (
        "global-teardown.ts must actually delete leaked rows — a report-only sweep does not "
        "recover an interrupted run's leaked agents."
    )
    assert re.search(r"LIKE\s+[^\n]*RUN_ID|`e2e-\$\{[^}]*runId", source, re.IGNORECASE), (
        "global-teardown.ts's DELETE is not visibly scoped to this run's own namespace "
        "(`e2e-${RUN_ID}-%`) — an unscoped sweep would delete a concurrent run's in-flight rows."
    )
    assert "<> ALL" in source or "!= ALL" in source, (
        "global-teardown.ts's DELETE does not exclude the protected seeded ids — nothing stops "
        "an unscoped or mis-scoped sweep from deleting the seeded workspace/tenancy anchors."
    )
