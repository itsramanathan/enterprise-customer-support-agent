# Dream — 2026-08-31, TASK-0016 corpus management interface (Phase 2 closes)

Session: Fable orchestrating seven subtasks (.1 opus records, .2/.3 opus backend in
parallel sub-worktrees, .4/.5 sonnet frontend, .7 sonnet headed proofs, .8 fable endgame)
plus two fix rounds and the phase-wide batch re-gate, on branch `phase-2`, from briefs to
`complete` merged at `18db460`, re-gated green at `04eab00` (check exit 0, 0 blocking / 11
warnings). Companion records: contracts §16 + §16.9, `TASK-0016.{yaml,risk,analysis,
subtasks}.yaml`, briefs `.harness/briefs/TASK-0016.*` including the endgame-carryforwards
file, checkpoint 005.

## Outcome

- A person can now do to a corpus what the backend could only do to rows: create and edit
  URL sources with validated crawl settings, search and filter hundreds of sources, select
  and bulk train/disable/enable with per-id outcomes, re-enable with the truth ("must
  train again") stated on the row, and see sync state, per-page failures and page
  provenance on the screen.
- The task's hardest decision was not a feature but a contradiction: §16.4 said enable
  "leaves active_version_id alone" AND "comes back with no active version". Both could not
  hold at HEAD. Resolution — conditional clear (real re-enable nulls both columns under a
  SQL guard; the idempotent path touches nothing) — required amending the single-writer
  activation-atomicity invariant to two guarded writers, each guard asserted as a literal
  string, with a quiescence argument (the CAS requires `disabled_at IS NULL`, enable's
  guard requires `IS NOT NULL` — disjoint by construction). Proven non-vacuous in three
  directions, including a third-writer mutation nobody had asked for.
- All 8 §16.8-frozen e2e titles pass headed; full e2e 69/69; the phase-wide re-gate
  re-stamped 15 tasks at final HEAD.

## What the harness taught this time

- **Fixture fidelity is a contract.** e2e seeders stamped "active" snapshots with version
  status `'staged'`; the fixed retrain-notice predicate correctly refused them and three
  frozen proofs failed. The product was right; the fixture lied. Seed what the real write
  path writes.
- **A subtask that cannot touch `src/` cannot probe any structural invariant** — every
  AST-walking invariant reads `src/` exclusively, so a fake-only probe proves behaviour
  and nothing else. Bit twice (enable-shape probe; the 0011 pairing CHECK mirrored into
  the fake only by diligence). Deserves a mechanism, not a note.
- **Attestation boundaries are exact, not intuitive.** A carry-forwards commit under
  `.harness/briefs/` after gates ran re-staled all three fresh gates; `checkpoints.md`
  would have been free. The `commits:` field is hand-maintained, must contain only
  implementation commits, and must form an ancestor chain — for a multi-worktree task
  that means the first-parent chain, discovered only when the re-gate failed on it.
- **Peer review between subagents caught what no suite did.** .3 found the stale-serving
  defect; .2 falsified .3's unconditional fix with the mirror-image availability defect;
  .3's idempotency fixture only became load-bearing after .2 named the vacuity. .2 also
  retracted an inference it had reported as measurement, unprompted, and corrected the
  ledger. The finding and the fix repeatedly came from different people.
- **Silent agents are not progress.** Two implementers idled ~5h waiting on their own
  backgrounded check notifications; the environment separately reaped three background
  re-gate drivers. The recoveries that worked: poll worktrees, take over verification,
  run long batches as chunked foreground calls with per-task commits so a kill loses
  nothing. Also: check ancestry before acting on a named sha — three integration pings
  named three moving targets, and a merge-base check was what prevented a duplicated
  merge.
- **The flake tax is real and priced.** ~1 random spec per full-suite headed roll
  (durable-jobs restart, url-journey 1280 — the recorded LIM shapes). 0015's gate took 3
  rolls, 0016's 4. A mid-batch "fix" (pruning leaked infra rows) silently rolled back on
  an FK and the pass that followed was variance — the correcting note is in checkpoint
  005, because a commit message that credits a fix that never ran is a lie with a long
  shelf life.

## Deferred / scheduled

Reviewer findings R1–R4 (select-all >100 sources makes bulk unusable at scale; N+1
sync-state reads on the unpaginated path; `allowed_ports` unbounded route-side; three
small frontend nits) and the harness ideas (frozen-proof-id cross-check; fake/Protocol
agreement mechanism) live in `.harness/briefs/TASK-0016.endgame-carryforwards.md`.
