# Dream — 2026-08-28, Phase 2 slice 1 and the P2 defect batch

What happened, what it taught, phrased so the next session can act on it.

## Outcome

One session (b237b9c3) took the repo from "fix 16 U1 half-written, gates
stale" to Phase 2 slice 1 `complete` (TASK-0004), then through the release
handoff's NO-GO — four defects (P2-033/034 critical, P2-037/038) each with a
root-cause record, a risk YAML and RED→GREEN fixes (TASK-0006..0009) — and a
full re-verification on a clean environment (`compose down -v` → rebuild →
migrate → reseed → eight tasks re-gated). Two harness holes surfaced by that
work were closed in the same session (fix 17: `complete` entailment; fix 18:
browser failure artifacts, reconcile robustness). Final state: `check.py`
0 blocking / 9 warnings, 1043 pytest, 28/28 headed Playwright, ~150 commits
pushed to `origin/dev` (`05d62ec..953db66`). Fable planned and reviewed;
Sonnet subagents implemented, one at a time.

## Lessons (imperative)

- Never accept a subagent's report; re-run every claimed command and check
  out each RED commit to prove it was red at its parent. This caught a
  chunkless activation (EXP-0010), literal pool sizes, an uninstalled log
  filter, and a fake-only test seam — none visible in the reports.
- Never promote a task status from a script unconditionally; promote only
  inside `if [ $rc -eq 0 ]`, and let check.py be the net (EXP-0011).
- Always entailment-check every status that is a superset of another;
  `complete ⊇ verified` was checked for the subset only (fix 17).
- Always preserve the tail of a runner's output and its failure artefacts
  before the next run can overwrite them; a bare "1 failed" is not evidence
  (fix 18-A). When a suite fails once, capture `grep ^FAILED` in the same
  command that reruns it.
- Never assume a reachable database is the right one: compare an instance
  identity (`pg_control_system().system_identifier` + database) across every
  process in the stack; host/port are exactly the ambient values that lie
  (TASK-0006).
- Always batch harness-tool commits separately from product commits, because
  every non-attestation commit stales every verified gate; plan one re-gate
  per batch. `TASK-NNNN.analysis.yaml` and `docs/releases/` are not
  attestation paths — land them before gate evidence, or accept the re-gate.
- Always quote ledger prose that contains `: ` — YAML turns it into a
  mapping and a tool downstream crashed silently (fix 18-B); lint field
  shapes, never trust "the tool printed output" as "the tool wrote the
  record".
- Always reproduce the reported defect shape before fixing; the reported
  mechanism for P2-033 (an unreachable port) did not reproduce — a reachable
  *wrong* instance did, and that is the class the fix had to close.
- Prefer widening a defect to its real class when the scan says so: the
  "unstyled Data sources page" was twelve files including Phase 1's
  components; the fix was an invariant plus rules for all of them, not CSS
  for one page.
- Always translate exceptions at the service boundary and log the
  diagnostic with the request id — and verify the id actually *renders* in
  the log line, not just that the filter class exists.
- Always set `TMPDIR` to the scratchpad before running pytest inside the
  sandbox; it otherwise leaks `tmpXXXX/` into the repo root. Never
  `rm -rf tmp*/` there — `tmp/` is tracked.
- Prefer registering an unprovable leg as a sanctioned limitation with a
  review date over laundering a claim or manufacturing a failure.
- Always stamp `implementation_started_at` before the first implementation
  commit; the risk YAML's ordering check depends on it.
- Risk-YAML lint matches every token of an illegal-transition head and every
  actor role against a single evidence claim; write the claims to contain
  those tokens.
