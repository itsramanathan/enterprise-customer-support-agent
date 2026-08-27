# Fix 02 — Discovery categories beyond routes and repository methods

Closes review point #12. Hard prerequisite for TASK-0004, which introduces
`IngestionJob`, `ingestion_runner.py`, an activation state machine, pgvector
and embedding adapters, and provenance-producing flows — none of which the
current discovery layer can see.

## Problem (as it is at HEAD)

Universal invariants get their "universal" from discovery: `tests/invariants/
_discovery.py:26` (`iter_api_routes`), `_frontend_discovery.py:81,90`
(`iter_page_routes`, `iter_layout_routes`), and `test_read_then_write_
atomicity.py:261` (`iter_repository_classes`, private to one test). A
component shape with no discovery function is invisible to every invariant —
a new background job or state machine ships with zero universal coverage and
nothing complains. `check_discovery_non_vacuous` (`check.py:1085`) guards
only tasks / invariants / doc pointers, not code-shape discovery.

## Design

Three parts, all mechanical, all fail-closed in BOTH directions.

### 1. Canonical categories — `tests/invariants/_discovery.py`

One module owns discovery. Move `iter_repository_classes` here from the
atomicity test (keep the test importing it — behaviour unchanged). Add a
registry:

```python
CANONICAL_CATEGORIES: dict[str, Callable[[Path], list[Discovered]]]
```

`Discovered = (category, identifier, path, line)`. Categories and their
discovery rule — every rule is AST or filesystem, never grep over raw text:

| category | discovery rule |
|---|---|
| `api_routes` | existing `iter_api_routes(create_app())` |
| `page_routes` | existing `iter_page_routes` |
| `repository_classes` | existing `iter_repository_classes` |
| `migrations` | `migrations/versions/*.py` (excluding `__init__`) |
| `persistent_entities` | `op.create_table("<name>", ...)` calls across migrations (AST `ast.Call` with func attr `create_table`, first arg `ast.Constant`) — one entry per distinct table |
| `audit_events` | call sites of `write_audit_event` anywhere under `src/` (AST) |
| `authorization_decisions` | every `Depends(<name>)` in a discovered route's dependant tree whose callable name starts with `require_` — reuse `iter_dependants` |
| `status_enums` | classes under `src/` with `Enum` in bases (AST), excluding `api/config.py` — this is the state-machine seed; a transition-table rule can extend it later |
| `provider_adapters` | classes under `src/**/adapters/**` whose bases include a name defined as a `Protocol` class under `src/**/ports/**` (AST over both trees) |
| `background_jobs` | (a) modules under `src/` whose name ends `_runner.py` or `_worker.py`; (b) any `asyncio.create_task(`, `BackgroundTasks`, or `@celery`/`@task`-style decorator call site (AST) |
| `scheduled_work` | imports of `apscheduler`, `schedule`, `croniter`, or a `*_scheduler.py` module under `src/` |
| `queue_consumers` | imports of `aio_pika`, `kafka`, `redis.asyncio` `consume`/`xread`, or a `*_consumer.py` module |
| `cross_service_calls` | `httpx`/`aiohttp` client construction sites under `src/` (AST, excluding tests) |
| `idempotency_boundaries` | functions/params with `idempotency` in the identifier (AST), and header access `Idempotency-Key` |
| `provenance_flows` | classes/functions with `provenance` in the identifier under `src/` (AST) |

Sonnet determines the TRUE present/absent state of each category at HEAD by
running the discovery, and writes that into the declaration below. Do not
guess; run it.

### 2. Declaration — `.harness/learned/repo-model/index.yaml`

New top-level block:

```yaml
discovery_categories:
  api_routes:           {present: true}
  page_routes:          {present: true}
  ...
  background_jobs:      {present: false}   # flips in TASK-0004
```

Rules:
- Every key in `CANONICAL_CATEGORIES` must appear, exactly once, no extras.
  `check.py` finding `discovery.category_undeclared` / `discovery.category_
  unknown`, blocking.
- New universal test `tests/invariants/test_discovery_matches_declaration.py`,
  parametrised over categories: `present: true` ⇒ discovery non-empty;
  `present: false` ⇒ discovery EMPTY. So when TASK-0004 adds a runner, the
  `background_jobs` test fails until the declaration flips — and flipping it
  triggers part 3.

### 3. Coverage — every present category has a universal invariant

Invariant records (`.harness/learned/invariants/INV-*.yaml`) gain an
optional list field `covers: [<category>, ...]`. `check.py`:

- `present: true` category with no ACTIVE invariant listing it in `covers` ⇒
  `discovery.uncovered_category`, blocking.
- `covers` naming an unknown category ⇒ `discovery.category_unknown`, blocking.
- An invariant's `covers` category must be `present: true` ⇒ else
  `discovery.covers_absent_category`, blocking (a proof over an empty set).

Existing universal tests that lack an INV record but are real proofs (e.g.
`test_mutating_routes_audited.py` → `audit_events`, `test_route_authz.py` →
`authorization_decisions`, `test_read_then_write_atomicity.py` →
`repository_classes`) get INV records created — with `derived_from` pointing
at the EXP or ADR that motivated them, `proof_kind: static` or `unit`,
`quantification: universal`, `proof_status` left for `check.py --write` to
stamp. Do not fabricate history; if no EXP exists, `derived_from: []` and a
one-line `origin:` note. Existing INV-SEC-0001 / INV-QA-0001 / INV-DB-0001
get `covers:` added for the categories they already prove.

**Disposition rule for what the sweep finds at HEAD** (the GREEN commit must
leave the real repo at zero unsanctioned blocking findings — "blocking and
unowned" is not a landing state):

- Discovered code that is **reachable from `create_app()`** (imported,
  directly or transitively, by `api/main.py`) ⇒ write the covering invariant
  inside this fix.
- Discovered code that is **blueprint-era and unreachable from the app**
  (the `adapters/**` stubs — slack/email/voice adapters, rails, planner,
  in-memory engines — subclass `ports/` Protocols but nothing wires them)
  ⇒ one named entry in `.harness/sanctioned-exceptions.yaml` per category,
  `owner: repo-owner`, `before_phase: 3`, reason "blueprint stubs, not
  wired; covering invariant due when first adapter is wired". That file is
  the designed disposition ledger; this is exactly its job. Record which
  discovered identifiers the entry covers so a newly wired one is not
  silently absorbed.
- Never flip `present` to hide a category.

Reachability is computed, not asserted: AST-walk imports from `api/main.py`
and report the reachable set alongside the discovery output.

**Identifier-seeded rules are labelled as such.** `idempotency_boundaries`
and `provenance_flows` (and the decorator half of `background_jobs`) find
vocabulary, not behaviour — the same weakness review point #11 names. They
are seeds so TASK-0004 has a slot to fill; the docstring of each must say
"identifier-seeded; strengthen to a structural rule when the first real
instance lands". The other categories are structural (AST shape, filesystem
convention, dependency tree).

### 4. Documentation

- `docs/harness-design.md`: new subsection "Discovery categories" — the table
  above, the two-way declaration rule, the coverage rule.
- SCHEMA comment for invariants (wherever the invariant field list lives —
  find it; likely `docs/harness-fix-plan.md` M-section or a comment in
  `check.py`): document `covers`.
- `IMPLEMENTATION_LOOP.md`: one paragraph — when a task introduces a new
  component shape, flip the declaration and add/extend a covering invariant
  BEFORE the task's gates run.

## Tests — RED first, own commit

`tests/invariants/test_discovery_categories.py` (new): one test per category
that builds a tiny synthetic `src/`+`migrations/` tree in `tmp_path`
containing exactly one instance of that shape and asserts discovery finds
it with the right identifier/path — and a second parametrised test that an
empty tree yields nothing for every category (no false positives).

`tests/invariants/test_discovery_matches_declaration.py` (new): as §2.

`tests/harness/test_check_discovery_categories.py` (new): temp harness
fixture cases for each of the five finding codes in §2/§3, plus a clean case.

Existing `test_read_then_write_atomicity.py` must pass unchanged after the
import move.

## Commits

1. `harness(fix02): RED — discovery categories, declaration, coverage`
2. `harness(fix02): GREEN — discovery registry, repo-model declaration,
   covers on invariants`

No gate runs. Report: per-category present/absent as discovered at HEAD;
any `discovery.uncovered_category` left blocking on the real repo and why;
test counts; mypy; shas; files.

## Non-goals

Transition-table state-machine analysis; TypeScript-side discovery beyond
page routes; retroactive proofs for absent categories.
