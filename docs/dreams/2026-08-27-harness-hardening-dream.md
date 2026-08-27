# Dream — 2026-08-27, harness hardening program (fixes 01–15)

What happened, what it taught, phrased so the next session can act on it.

## Outcome

Fifteen fixes landed on `dev` (13 planned from the external review plus two
found during the re-gate), each as a RED commit then a GREEN commit, each
implemented by a Sonnet subagent from a design doc in `docs/harness-fixes/`
and reviewed by re-running its claims before acceptance. Final state:
`check.py` exit 0 with zero blocking findings; TASK-0001/0002/0005
`verified` with nine provenance-complete gate passes; 822 tests; mypy clean
on the gate's full target; two seed agents in the database; 171 commits
local, none pushed.

## Lessons (imperative)

- Run the gate's exact commands when verifying, never a narrower habit.
  `mypy src tools` stayed green for ten fixes while the gate's `mypy src
  tools/harness tests` was broken by a dual module name.
- Re-derive a subagent's discovery results with an independent method
  before accepting "absent". Duck-typed adapters and raw `CREATE TABLE`
  were both invisible to rule-literal discovery.
- Put forbidden-probe writers (`check.py --write`, `risk verify`) before
  verdicts and gates in a re-gate; attestation-only writers after.
- Treat any tool that accepts an identity or id argument as a place an
  empty string can reach the ledger; validate at the argparse boundary and
  in the function.
- Check the shell's cwd before trusting a "no tests ran" or "no such file"
  result — one stale `cd e2e` produced a false regression alarm.
- Sequence RED strictly: write tests, run the full suite at that sha,
  paste the failing count in the commit body, then implement. Stash-based
  recovery is honest but was needed three times.
- An out-of-scope bug found mid-fix gets its own RED/GREEN pair before the
  current fix continues.
- Expect ruamel to parse `<digits>e<digits>` as float; git shas hit it.
- When a browser proof fails under one runner and passes under another,
  first ask who else was writing to the shared demo workspace at that
  moment — it was this session.
- A covering invariant and a sanctioned exception for the same finding
  cannot coexist; the exception dies as `dead_entry`. Use the limits
  ledger for known-uncovered scope instead.

## Open, tracked in `.harness/sanctioned-exceptions.yaml` (5 limitations)

Provider adapter stubs unreachable from the app (before phase 3); Playwright
suite-wide collection zeroing (accepted, review 2027-02); gate execution
paths hardcoded to REPO_ROOT; bare-command proofs have no runner;
harness-design §10 defect table needs a reconciliation pass.

## Next session

TASK-0004 (Phase 2, Knowledge slice 1): freeze `docs/specs/phase2-contracts.md`
first; flip discovery declarations for background_jobs / status_enums /
provider_adapters as the slice introduces them and write the covering
invariants before its gates run.
