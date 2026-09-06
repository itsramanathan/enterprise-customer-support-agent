# Dream — 2026-08-29, TASK-0012 secure file processing

Session: Fable orchestrating seven Sonnet groups (a–g) plus five review follow-ups on
branch `phase-2`, from proposal to `complete` with all eleven tasks re-gated (`check`
0 blocking at `db1a249`, 82 commits since `0ff2a63`, not pushed). Companion records:
`EXP-0014`, `INV-KNOW-0006/0007/0008`, release notes rev 6, `.harness/tasks/TASK-0012.yaml`
group and endgame notes, contracts §13, ADR 0041.

## Outcome

- Parse is a worker train stage (`scan → parse → sanitize → chunk → embed → stage →
  activate`), never the request; the version row's `content` is filled once via
  migration 0010's trigger one-shot at the single CAS site `record_parse_result`
  (ADR 0041 supersedes ADR 0039 §2.5's "never UPDATE content" — the plan moved
  parsing off the request path after that sentence was written).
- Parser child: spawn context, `RLIMIT_CPU` + memory ceiling, wall-clock kill, output
  cap, `str | ParseError` only; every parser library imported only in the child;
  parent policy is bytes + stdlib `zipfile` metadata.
- `MalwareScanner` port with `none`/`clamd`; scan metadata + `rescan` kind and admin
  route; download refuses `flagged`; job JSON exposes `failure_kind`; eight new
  translated failure kinds; ten env-backed fail-closed limits.
- Verification: 1413 pytest · mypy · 99 vitest · e2e 45 headless / 6 headed · live
  clamd EICAR proof · 24/24 risk claims · 11 verdicts · 11 gates.

## Lessons (imperative)

- Probe every boundary assumption before writing it into a brief. The brief said
  "RLIMIT_AS works on macOS"; Darwin/arm64 refuses `RLIMIT_AS` and `RLIMIT_DATA` in a
  fresh process. The fix is a fail-closed policy (`rlimit|none`, `none` refused outside
  dev/test, worker start probe), not a weaker default and not a skipped test.
- Keep every format-interpreting library inside the sandbox. A "pre-check" that opens
  hostile bytes with `pypdf` in the parent is the attack surface the child exists to
  contain. Pin it statically over every library name, not just `subprocess`.
- Never call a child entry point in-process in a test; it installed `RLIMIT_CPU` on
  pytest and SIGXCPU killed the suite. Exercise it through the real spawn path with a
  test-only seam the production allow-list refuses.
- A re-claim must skip the parser, not parse-and-discard: the CAS makes the write
  idempotent, but re-feeding hostile bytes to a child is a second exposure.
- Phrase execution-boundary claims as call-site pins plus the existing guard proof
  (INV-KNOW-0004). "The API never imports X" was unprovable once the guarded inline
  runner imported the pipeline transitively.
- A defaults-drift test must construct `Settings(_env_file=None)`; an operator's
  `.env` override is not drift. Found by the first gate run, cost one re-verdict cycle.
- Normalise ledger YAML through `dump_roundtrip` after every hand edit and run
  `test_record_preservation` before committing — twice this session an implementer
  reported the orchestrator's own drift as "pre-existing".
- Mark binary fixtures `-diff` in `.gitattributes`; `review.py` computes its range
  diff as text and a PDF that git guessed was text broke UTF-8 decoding.
- Review in a worktree with `PYTHONPATH=<worktree>/src` AND `.env` copied in AND the
  database downgraded from the main tree first for a migration RED — each omission
  produced a false result once.
- When a claim cannot be made true in the browser (malware flagging on a `none`
  scanner), narrow the claim with a dated note and prove it where it is true (api +
  live adapter) rather than staging a fake journey.
- Expose the closed-set identity (`failure_kind`) in the API; matching message text
  is a proxy that a UI task will later have to undo.
- Docker images without an arm64 manifest (`clamav/clamav`) run under
  `DOCKER_DEFAULT_PLATFORM=linux/amd64`; put the loopback host in the local `.env`.
- Owed to the between-tasks harness batch: sanctioned-limitation entries for the
  asyncpg SSL-upgrade flake, `test_infra_semantics` ERROR, the one-off crash-recovery
  flake, the `build-coming-next` fixture-teardown hang, and the Darwin memory-ceiling
  infra proof; plus fix 16 U2–U10.
