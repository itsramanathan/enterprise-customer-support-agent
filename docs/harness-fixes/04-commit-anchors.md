# Fix 04 — Valid task commit anchors

Closes review point #13. Today `TASK-0002.yaml:177` is `status: verified`
with `commits: []`; nothing in `check.py` looks at `commits` at all, while
`risk.py:874` and `SCHEMA.yaml`'s ancestry rule both *depend* on
`commits[0]` being real. Fix 01 made `commits[-1]` the review-range anchor,
which raises the stakes: an unchecked `commits` list is now load-bearing.

## Design — `check_commit_anchors` in `check.py`

Applies to tasks with `status` in `{verified, complete}`. Everything below is
a blocking finding; codes are new and go in `docs/harness-design.md`'s
finding table.

| condition | code |
|---|---|
| `commits` empty and no valid `commits_disposition` | `commits.empty` |
| an entry does not resolve (`git cat-file -e <sha>^{commit}`) | `commits.unresolvable` |
| an entry is not an ancestor of HEAD (`git merge-base --is-ancestor`) | `commits.unreachable` |
| entries not in topological order (each must be an ancestor of the next) | `commits.unordered` |
| an entry is attestation-only under fix 01's rule (touches no non-attestation file) | `commits.metadata_only` |
| `git diff commits[0]^..commits[-1] --name-only` shares **zero** paths with `reconciliation.actual_files` (or, if absent, `predicted_files`) — applies only when that declared set is non-empty | `commits.range_disjoint` |
| declared file set is empty (no `actual_files`, `predicted_files: []`) on a task **without** `retro_normalized` | `commits.files_undeclared` |

**Pre-flight result at HEAD (run by the designer, 2026-08-27):** TASK-0005's
12 entries all resolve, are ordered, reachable, none metadata-only, range
overlap 28/28 → passes every rule. TASK-0001's 12 entries all resolve,
ordered, reachable, none metadata-only — but it is `retro_normalized` with
`predicted_files: []` and no reconciliation block, so `range_disjoint` has
nothing to compare against. That is why the rule is scoped as above: a
retro-normalized task with no declared set is reported as `[WARN]
commits.retro_unanchored TASK-0001` (warn level, non-blocking, printed every
run) rather than blocked — the same visibility treatment as
`commits.migrated`. A non-retro task with an empty set is a real defect and
blocks. Do not add `predicted_files` to TASK-0001 to silence it.
| `commits_disposition` present but malformed / on a task that also has commits | `commits.disposition_invalid` |

`commits_disposition` (new optional task field, document in SCHEMA.yaml):

```yaml
commits_disposition:
  kind: migrated          # only value for now
  reason: "<why history is not recorded>"
  owner: repo-owner
  recorded_at: "2026-08-27"
```

It exempts **only** `commits.empty`. Never silently: `check.py` emits a
**warn-level** (non-blocking) finding `commits.migrated TASK-NNNN` every run
so a migrated task stays visible — use the existing warn level, do not
invent a third severity. SCHEMA.yaml must document the field in the same
GREEN commit if `check_schema_conformance` rejects unknown fields (verify
this first); that makes GREEN a non-attestation commit — expected, covered
by the single re-gate at the end (the limits-ledger fix 09 will absorb this into the disposition
ledger; until then it prints here).

Short shas are accepted on input; the check resolves and compares full
shas. `risk.py:874`'s ancestry rule keeps working unchanged because it
already resolves through git.

### Repair of the existing ledger — mechanical, not invented

For `TASK-0002` (`commits: []`, verified):

1. Recover candidates mechanically: `git log --reverse --format=%H --grep
   'TASK-0002'` intersected with commits whose diff touches any of the
   task's `predicted_files` / `reconciliation.actual_files`, on `dev`.
2. If that yields a non-empty, ordered list that satisfies every rule above,
   write it into `commits:` — with a comment line above the block naming
   the recovery command, so the provenance of the list is on record.
3. If it yields nothing usable, add `commits_disposition: {kind: migrated,
   reason: "<what the search found and why it is insufficient>", owner:
   repo-owner, recorded_at: 2026-08-27}`. Do not guess shas.

`TASK-0001` and `TASK-0005` already list commits: the check must pass on
them as-is, or the report must say exactly which rule they fail and why
(that is a real finding — do not edit their lists to make the check pass).

`TASK-0003` (abandoned) and `TASK-0004` (proposed) are out of scope — the
check does not apply to those statuses.

## Tests — RED first, own commit

`tests/harness/test_check_commit_anchors.py` (new), temp git repo fixture
style from `test_gate_provenance.py`, one case per finding code, plus:
clean case; `commits_disposition` suppresses only `commits.empty`; short sha
accepted; a task with `status: gated` is not checked; an attestation-only
commit (dream doc) listed in `commits` → `commits.metadata_only`.

Real-ledger test: `test_real_ledger_has_no_commit_anchor_findings` runs the
check over `.harness/` and asserts zero findings — this is RED today because
of TASK-0002 and goes GREEN only via the repair in §Repair.

## Commits

1. `harness(fix04): RED — commit anchors validated for verified/complete tasks`
2. `harness(fix04): GREEN — check_commit_anchors, commits_disposition, TASK-0002 history recovered`
   — the TASK-0002 edit lives in this commit; it is a ledger-record change
   and attestation-only under fix 01, but it is bundled here because it is
   what turns the real-ledger test green.

No gate runs. Report: what the TASK-0002 recovery search found (exact
command and result), which path (§2 or §3) was taken, per-rule results for
TASK-0001/0005, counts, mypy, shas, files.

## Non-goals

PR linkage; multi-branch reachability; rewriting TASK-0001/0005 histories.
