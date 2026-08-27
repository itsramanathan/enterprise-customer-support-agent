# Fix 01 — Attestation-aware gate freshness and bounded review range

Closes D6 (gate staleness half-life of one commit) and review points #2/#3
from `docs/harness-review-assessment-2026-08-26.md`. Deliberately NOT a
dependency-impact classifier — that would be a new trust surface. This is an
allowlist, declared in the repo, fail-closed.

## Problem (as it is at HEAD)

`tools/harness/_gate_provenance.py:62` — `LEDGER_TASK_RECORD_RE` matches only
`.harness/tasks/TASK-NNNN.yaml`. `recorded_head_is_fresh` (line ~120) walks
every commit between a gate's `head_sha` and HEAD; if any file in any of
those commits fails that one regex, the gate is stale. Committing a dream
doc, an experience record, or an assessment stales all nine gates in the repo.

`tools/harness/review.py:178` refuses any `--range` whose head is not the
current HEAD, so the review range grows with every unrelated commit.

## Design

### 1. Attestation allowlist — `.harness/attestation-paths.yaml`

```yaml
# Paths whose commits are ATTESTATION, not implementation: committing them
# records evidence or learning about the code; it does not change the code.
# A commit is attestation-only iff EVERY file it touches matches one of
# these regexes (anchored, full path from repo root). Anything else — one
# unmatched file in the commit — stales every gate recorded before it.
# Unclassified = stale. This file is validated by check.py; see forbidden.
version: 1
patterns:
  - '^\.harness/tasks/TASK-\d{4}\.yaml$'          # gate/verdict writes
  - '^\.harness/learned/experiences/EXP-\d{4}\.yaml$'
  - '^\.harness/checkpoints\.md$'
  - '^docs/dreams/[^/]+\.md$'
  - '^docs/harness-[^/]+\.md$'                    # defects, design, assessments
  - '^docs/harness-fixes/[^/]+\.md$'
```

Hard rules (enforced in code, tested):

- **Built-in floor.** `LEDGER_TASK_RECORD_RE` stays in code as the floor. If
  the allowlist file is missing, unreadable, malformed, or `version != 1`,
  freshness uses the floor only and `check.py` raises a blocking finding
  `attestation.allowlist_unloadable`. Never silently widen or narrow.
- **Forbidden prefixes.** A pattern that can match anything under `src/`,
  `tests/`, `tools/`, `frontend/src/`, `e2e/`, `migrations/`,
  `.harness/tasks/SCHEMA.yaml`, `.harness/tasks/RISK-SCHEMA.yaml`,
  `.harness/tasks/*.risk.yaml`, `.harness/sanctioned-exceptions.yaml`, or
  `.harness/attestation-paths.yaml` itself is refused: `check.py` blocking
  finding `attestation.forbidden_pattern`, and `recorded_head_is_fresh`
  ignores that pattern (uses the floor). Test by feeding each forbidden
  path to every pattern: `re.match` must be None.
- **Reasoning is recorded.** `recorded_head_is_fresh` returns
  `FreshnessResult(fresh: bool, reason: str, skipped_commits: list[str],
  offending: tuple[sha, path] | None)`. `gate_is_valid_pass`'s stale
  message must name the first offending commit and file. Keep a thin
  bool-returning wrapper only if existing callers need it — prefer
  updating callers.

### 2. Bounded review range — `review.py`

Accept `--range BASE..HEAD` where the range head is:

- current HEAD (today's rule, unchanged), **or**
- the task's `commits[-1]` (the last implementation commit on record), and
  `recorded_head_is_fresh(commits[-1], current_head)` is true under §1.

Otherwise refuse with a message that says which of the two anchors it
expected and, if `commits` is empty, says so ("record implementation commits
on the task first"). Do NOT invent a first/last-impl field — `commits:`
already exists in SCHEMA.yaml and TASK-0005 uses it. `agentic_loop.head_sha`
then equals `commits[-1]`, and `gate_is_valid_pass` already runs
`recorded_head_is_fresh` on it, so the verdict stays valid across later
attestation commits without any change to check.py's gate logic.

### 3. Documentation

- SCHEMA.yaml comment block on `head_sha`: update "ancestor reachable
  through task-ledger-only commits" to "attestation-only commits, see
  `.harness/attestation-paths.yaml`".
- `docs/harness-design.md`: replace the freshness paragraph; add the
  forbidden-prefix list and the "unclassified = stale" sentence.
- `docs/harness-defects-2026-08-26.md` D6: append "Resolved by fix 01".

## Tests — RED first, own commit

`tests/harness/test_attestation_freshness.py` (new; use the temp-git-repo
fixture style already in `tests/harness/test_gate_provenance.py`):

1. Gate recorded at C1; C2 touches only `docs/dreams/x.md` → fresh.
2. C2 touches `docs/dreams/x.md` **and** `src/x.py` → stale; reason names C2
   and `src/x.py`.
3. C2 touches `tools/harness/anything.py` → stale.
4. C2 touches `.harness/tasks/TASK-0099.risk.yaml` → stale (risk evidence is
   not attestation).
5. Allowlist file absent → only the floor applies: dream-doc commit → stale;
   task-record commit → fresh.
6. Allowlist file malformed / `version: 2` → same as 5.
7. Allowlist contains `'^src/.*'` → that pattern ignored; `src/x.py` commit →
   stale.
8. Every pattern in the real `.harness/attestation-paths.yaml` fails to match
   each forbidden path (parametrised over the forbidden list).

`tests/harness/test_check_attestation.py` (new):

9. `check.py` on a temp harness dir with a forbidden pattern →
   `attestation.forbidden_pattern` blocking finding.
10. Allowlist absent → `attestation.allowlist_unloadable` blocking finding.

`tests/harness/test_review.py` (extend):

11. `commits: [C1]`, HEAD = C2 (dream doc only), `--range C0..C1` → accepted;
    written `head_sha == C1`.
12. Same but C2 touches `src/` → refused.
13. `commits: []`, `--range C0..C1` with HEAD = C2 → refused, message says
    record commits first.
14. `--range C0..Cx` where Cx is neither HEAD nor `commits[-1]` → refused.

Existing tests in `test_gate_provenance.py` that assert "any non-ledger
commit stales" must be re-read: the ones using `src/`/`tools/` paths stay
valid; any that used a docs path as the stale trigger must change to a
`src/` path — do not delete them.

## Commits

1. `harness(fix01): RED — attestation freshness and bounded review range`
   — tests only, plus the new `.harness/attestation-paths.yaml` is NOT
   included here (test 5/10 need it absent in fixtures anyway; real file
   lands in GREEN). Suite must fail on exactly the new tests.
2. `harness(fix01): GREEN — attestation allowlist, freshness reasoning,
   review range bound to commits[-1]` — code, allowlist file, docs.

No gate runs in either commit. Stop after GREEN and report: test counts
before/after, `mypy src tools` output, the exact list of changed files.

## Non-goals

Transitive dependency impact; "reaffirmation" records; any change to
developer_loop/browser_qa recording (they run at HEAD and stay that way);
commit-anchor validation (fix 04).
