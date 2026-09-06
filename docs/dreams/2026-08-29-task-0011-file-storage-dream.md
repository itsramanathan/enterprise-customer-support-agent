# Dream — 2026-08-29, TASK-0011 file storage foundation

Session: Fable orchestrating seven Sonnet groups (a–d, e+f, g) on branch `phase-2`,
from proposal to `complete` with all ten tasks re-gated (`check` 0 blocking at
`7cdaeb0`). Companion records: `EXP-0013`, `INV-KNOW-0005`, release notes rev 5,
`.harness/tasks/TASK-0011.yaml` group notes.

## Outcome

- Contracts §12 + ADR 0039; migration 0009; streaming `BlobStore` port + local
  adapter; reserve→stream→written→finalize under a row-locked quota; upload/
  download/storage routes; reconciler as a job kind on its own queue with a
  job-carried workspace scope; `Source.file` type; API-driven e2e journey.
- Four in-task §12 revisions, all before any gate. Two suite-wide latent defects
  fixed at the class (pinned-clock cookies vs wall-clock verification; backdated
  fixtures vs the live reconciler).
- 46 implementation commits, 35/35 blocking claims verified, ten verdicts, ten
  gates, one transient gate failure passed on re-gate.

## Lessons (imperative)

- Inject the same clock on both sides of every expiring artefact. A test that
  pins `NOW` for issuance while the app verifies with wall-clock is a bomb with
  a calendar fuse; it went off at 2026-08-29T00:00Z and was first misread as
  the implementer's regression. `create_app(now=)`; sweeps take `now`; never
  backdate rows.
- Treat every shared-database sweep as a tenancy question. A reconciler that
  spans workspaces, run by a test with a store that cannot see other tenants'
  objects, orphans real rows. Scope the run (and the job row) by workspace;
  include the partition key in every uniqueness rule (`(kind, queue)`).
- Prove REDs in a scratchpad worktree with `PYTHONPATH=<worktree>/src` and
  print `enterprise_support_agent.__file__` first. The editable install resolves
  the main checkout; three "not red" alarms were this.
- Never verify against an implementer's dirty tree. `inspect.getsource`
  misaligned to a `SyntaxError` and tenancy tests 401'd — moving "flakes" that
  were files changing under the process. `git status --short` empty, or a
  worktree at a commit.
- When your number disagrees with a report, ask what changed between the two
  runs (time, a live service, a dirty tree) before assigning blame. Both the
  reviewer's "1225 passed" and the implementer's "45 failed" were true.
- Reject filtered pytest counts. "1142 passed" was two `-m` runs that hid a
  failing invariant; the combined `pytest -q` is the only final number.
- Quote all-digit commit shas in ledger YAML (`0538315`, `4321220`, `5272717`,
  `4749655`, `66375e4` parse as int/float); `risk verify` crashes otherwise.
- The amendment classifier keys on a removal event; declare `proof_amended:
  strengthened` for additive edits, re-propose on a clean file for anything
  else — never edit the flagged file back into shape.
- A gate loop must stage exactly the files it produced; a `git add` with a
  missing pathspec stages nothing and the next gate refuses the dirty tree.
  Detach long loops with `nohup` and watch the log; tool timeouts kill them.
- Stand every implementer down before running gates; a concurrent full-suite
  run on the shared stack is a live source of gate flakes.
- Say the same order twice when reports cross in flight; three messages were
  read as duplicates of earlier, different orders.
