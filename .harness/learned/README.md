# .harness/learned/ — field reference

This directory holds the harness's persistent memory: `experiences/EXP-*.yaml`
(mistakes made, root cause, correct rule), `invariants/INV-*.yaml` (a rule
promoted from an experience, with a proof that enforces it), `skills/*.md`
(patterns for a recurring kind of work), and `repo-model/index.yaml` (facts
about repo structure/conventions). `evals/README.yaml` is generated FROM the
invariants by check.py (tools/harness/check.py, landing in a later unit) — do
not hand-edit it; a hand-edited drift from what the invariants say is itself
a check.py failure.

This document is the schema for the fields on those records. It exists
because RC5 (see docs/harness-fix-plan.md §1) — memory with no truth
maintenance — is a real defect class, not a hygiene concern: a Phase 0
simplification written into `skills/add-api-route.md` ("connections are
opened and closed per call … do not introduce a pooled/global connection
without an explicit ADR") was correct advice for Phase 0, got treated as a
normative rule with no expiry attached to it, and later generated a real
concurrency defect when the constraint that justified it (no atomicity
declared yet) had quietly stopped applying. The fields below exist to make
that failure mode structurally visible instead of silent.

## Fields common to experiences and invariants

These fields are additions on top of the existing EXP-*/INV-*.yaml shape
(see any file in `experiences/` or `invariants/` for the fields already in
use: `id`, `statement`/`mistake`+`root_cause`+`correct_rule`, `severity`,
`derived_from`, `proof`, `proof_status`, `created_at`, `last_verified`,
`superseded_by`, `state`). This document only covers what's NEW.

### `preconditions`
**What:** the conditions under which this record's rule actually applies —
not "when might this be relevant" (that's `trigger.when`, already on
experiences) but "what has to be TRUE about the codebase for the rule to be
correct advice."
**Who writes it:** whoever authors/promotes the record (the agent extracting
the lesson, or a human).
**When:** at authoring time, alongside the rule itself — not backfilled
later.
**What refuses without it:** check.py (M1.6) requires every record to state
its preconditions; a record missing this field is flagged `stale` by
check.py and excluded from retrieval (M6) until repaired. Retrieval's
risk-tag matching (retrieve.py, M6) also reads this field to decide whether
a matched record is actually applicable to the surface at hand, not merely
topically nearby.
**Example (retrofit target):** `add-api-route.md`'s connection-per-call rule
should have carried `preconditions: "no atomicity mechanism has been
declared for this route's writes (see RISK-SCHEMA.yaml atomicity block);
Phase 0/1 simplicity is still the active tradeoff"` — see the backfill note
below.

### `not_applicable_when`
**What:** the inverse of `preconditions` — explicit conditions under which
following this rule would be WRONG, stated affirmatively rather than left as
an inference from `preconditions`'s absence. Two fields instead of one
because "preconditions not met" and "this actively should not apply here"
read differently to whoever's deciding whether to follow the advice, and a
retrieval match should be able to print the second one as a warning rather
than silently withholding the record.
**Who writes it:** same as `preconditions`.
**When:** authoring/promotion time; may also be appended later when a
counterexample is found (see `counterexample` below) without rewriting the
original rule.
**What refuses without it:** not independently enforced — `preconditions`
carries the enforcement weight (a record failing its preconditions check is
excluded from retrieval regardless of whether `not_applicable_when` is also
populated). This field exists for clarity of the excluded record's rendered
reason, and for records where "not applicable when X" is easier to state
precisely than "applicable only when not-X".

### `expires_when`
**What:** a concrete, checkable condition (not a date) under which this
record should be treated as superseded even though nothing has formally
superseded it yet — e.g. "a task declares an atomicity mechanism other than
`none` for a route this rule would otherwise apply to" or "ADR-0037 or later
lands." This is the field the RC5 failure mode above is missing: the
connection-per-call rule had an implicit expiry (once atomicity got
declared) that was never written down, so nothing could ever notice it had
expired.
**Who writes it:** authoring/promotion time, by whoever writes the rule —
if you can't state what would make this rule stop being true, that's a
signal the rule may be underspecified, not that the field can be skipped.
**When:** at authoring time.
**What refuses without it:** check.py (M1.6) flags a record with no
`expires_when` as a candidate for review (not a hard failure by itself —
some rules genuinely have no natural expiry, e.g. a security invariant like
INV-SEC-0001) but COMBINES with `last_verified_sha` staleness: a record
whose `expires_when` condition is now true, per a check.py-computed signal
(e.g. it can detect an atomicity mechanism has since been declared where
this record's `preconditions` said none existed), is excluded from
retrieval and printed in check.py's "stale memory withheld" listing (M6).

### `last_verified_sha`
**What:** the commit sha at which this record was last confirmed still
correct — distinct from the existing `last_verified` date field, which
records WHEN but not against WHAT state of the repo. A record can have a
recent `last_verified` date and still be checking a codepath that no longer
exists, if the date was bumped without re-reading the referenced files.
**Who writes it:** check.py (M1.2/M1.6), mechanically, whenever it
successfully re-runs this record's `proof` (for invariants) or confirms the
referenced files in `scope.files` (for experiences) still exist and still
contain the pattern the record describes. NOT hand-set — a human-edited
`last_verified_sha` with no corresponding check.py run is exactly the kind
of self-certifying record this field exists to prevent.
**When:** every time check.py runs and the record's proof/scope check
passes.
**What refuses without it:** an invariant with `proof_status: passing` but
no `last_verified_sha`, or one whose `last_verified_sha` is not an ancestor
of HEAD, is treated by check.py as unverified at HEAD — it fails M1.2's
requirement that a `passing` proof actually pass AT HEAD, not merely at some
unrecorded point in the past.

### `counterexample`
**What:** a real instance where this record's rule, if followed exactly as
first stated, would have been wrong or insufficient — the field that lets a
record accumulate a track record of its own limits without being rewritten
each time. Optional (most records will have none), but when populated it's
a concrete case, not a hypothetical: what happened, why the rule as stated
didn't cover it, and (if resolved) how `preconditions`/`not_applicable_when`
were updated in response.
**Who writes it:** whoever discovers the counterexample — typically the
agent that hit the gap, at the point they hit it, cross-referenced by
`derived_from` back to the new EXP-* record describing the discovery.
**When:** at discovery time, appended (existing counterexamples are never
deleted, only added to).
**What refuses without it:** nothing directly; this field is evidentiary,
not gating. It does feed `not_applicable_when` and `expires_when` review —
a record accumulating counterexamples without those two fields tightening
in response is a signal for a human to look at, surfaced by check.py as an
informational note, not a failure.

### `risk_tags`
**What:** the risk-dimension labels this record is relevant to, matching the
vocabulary risk YAMLs use to describe surfaces (see RISK-SCHEMA.yaml):
values like `actors`, `tenancy`, `state-transition`, `atomicity`,
`concurrency`, `trust`, `migration`, `deploy-env`, `seed-fixture`. This is
what lets retrieval surface a record by the SHAPE of risk a new task
declares (e.g. "this task's risk YAML declares a `concurrency.contended`
resource") rather than only by filename/path proximity to a past incident —
INV-SEC-0001 today only surfaces if a predicted file happens to be near
`frontend/src/lib/auth/session.ts`; a session-adjacent surface with a
differently-named file would miss it under path matching alone.
**Who writes it:** whoever authors/promotes the record. For invariants
promoted from an experience, typically inherited from the experience's
`trigger.when` conditions, translated into the fixed vocabulary above.
**When:** authoring/promotion time; a one-time backfill pass is required for
the three existing invariants (INV-SEC-0001, INV-DB-0001, INV-QA-0001) and
six experiences before retrieve.py's risk-tag matching stage can use them
(M6's "one-time backfill, ~30 min" from the plan).
**What refuses without it:** retrieve.py's risk-tag matching stage (M6)
cannot match an untagged record by risk dimension — it falls back to
path/keyword matching only, which is the exact weaker signal this field is
meant to supersede for CRITICAL invariants specifically (M4/M6: critical
invariants print unconditionally regardless of matching, so `risk_tags`'
main leverage is on experiences and skills, not on the always-printed
critical invariant set).

### `maturity`
**What:** on a LEARNED record (not the RISK-SCHEMA per-claim `disposition`,
which is a different field on a different document — see the note below),
this states how load-bearing the record's rule currently is:
`draft | trusted | deprecated`. A `draft` record is a first-pass extraction
not yet cross-checked against a second incident or review; `trusted` has
survived at least one retrieval-and-application cycle without a
counterexample; `deprecated` is superseded but kept for `derived_from`
lineage rather than deleted.
**Who writes it:** `draft` by whoever first authors the record; promotion to
`trusted` or `deprecated` by check.py or a human reviewer, recorded with the
promoting commit implicitly available via git blame (no separate sha field
— `last_verified_sha` already carries that for invariants; for experiences
and skills, git history is the record).
**When:** `draft` at creation; re-evaluated whenever check.py runs and finds
either a passing re-verification (candidate for `trusted`) or a
`counterexample` entry (candidate for `deprecated`, pending review).
**What refuses without it:** retrieval (M6) still serves `draft` records
today (the corpus is small — see the plan's explicit call not to
over-engineer retrieval ranking) but check.py's stale-record report lists
draft records separately so a human can see what hasn't been cross-checked.
**Naming collision, flagged rather than silently resolved:** `maturity` here
(learned records: `draft|trusted|deprecated`) is UNRELATED to
`RISK-SCHEMA.yaml`'s `disposition`/`required_by` pair on risk-claim evidence
rows, even though the plan document (docs/harness-fix-plan.md, M5) uses the
word "maturity" for that risk-claim concept too. Two different fields, two
different documents, same English word in the source plan — do not conflate
them when implementing risk.py or check.py.

## `kind:` on invariants

**What:** every `invariants/INV-*.yaml` record gains a `kind` field
classifying what TYPE of proof backs it:
`unit | api | infra | browser | static`.
**Who writes it:** whoever authors/promotes the invariant, based on what its
`proof.command` actually runs (a pytest unit test → `unit`; a Playwright
spec → `browser`; a test tagged with the `infra` marker against real compose
Postgres → `infra`; a static/lint-style check with no runtime → `static`;
an API-level integration test → `api`).
**When:** authoring/promotion time; backfill required for the three existing
invariants (INV-SEC-0001: `browser`+`unit` — it has both a unit proof and a
browser-level forged-cookie spec, so use the STRONGER kind present, `browser`;
INV-DB-0001: `static`; INV-QA-0001: `browser`, once its currently-unwritten
proof lands).
**What refuses without it:** check.py's M1.2 re-execution step uses `kind`
to pick the right collection command shape (`pytest --collect-only -q` for
`unit`/`api`/`infra`, `npx playwright test --list` for `browser`) rather
than guessing from the proof path's extension; an invariant missing `kind`
fails check.py validation.
**Flagged, not resolved — a second, DIFFERENT field also named `kind` exists
on the same invariant records per a different reading of the plan:**
`docs/harness-fix-plan.md` §M4 separately says "Invariant YAMLs gain
`kind: universal | per-instance`" ("a `universal` invariant's proof IS its
enumerating test"), describing whether the invariant's proof ranges over ALL
instances of something (e.g. every API route) or just one instance it was
written against. That is a genuinely different axis from the proof-TYPE
classification above (`unit|api|infra|browser|static`), and the plan uses
the same field name `kind` for both. This document follows the schema-field
list given for this unit's deliverable (`unit|api|infra|browser|static`);
whoever implements U5 (the invariant suite, M4) and U1 (check.py, M1) needs
to resolve the collision — either rename one of the two fields (e.g.
`proof_kind` vs `quantification`) or merge them into a single richer
enum — before both land on the same YAML files. Do not silently pick one
side while writing tool code; it changes what check.py and the invariant
suite each read.

## Skills (`skills/*.md`)

Skills are markdown, not YAML, but carry the same applicability obligation.
Add a frontmatter block (or a leading `## Applicability` section if the
skill predates frontmatter, as all three current skills do) with:
`preconditions`, `not_applicable_when`, `expires_when`, `last_verified_sha`,
`risk_tags` — same meaning and same writers as the YAML fields above,
adapted to prose. `add-api-route.md`'s connection-per-call rule (see the
opening example) is the concrete backfill target: it needs
`expires_when: "an atomicity mechanism other than none is declared for the
route in its task's risk YAML"` and `preconditions: "Phase 0/1 scope — see
file docstrings"` added, not rewritten — the rule was right for its scope,
it just never said so machine-readably.
