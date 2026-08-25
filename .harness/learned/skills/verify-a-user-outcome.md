# Skill: verify a user outcome

Green unit tests are not evidence a user outcome works. See `EXP-0002`:
three serious defects (unsigned cookie, infinite redirect loop, a
collapsed unreadable card) passed typecheck, lint, build, and 24 unit
tests, and were only found by opening a browser.

## Applicability

- **preconditions:** the task's `user_outcome` is browser-observable
  (per SCHEMA.yaml, true almost always).
- **not_applicable_when:** a task's `user_outcome` is purely internal/
  non-UI (e.g. a migration, a CLI tool) with no browser surface to
  check — `gates.browser_qa` is then not applicable rather than skipped.
- **expires_when:** no natural expiry — this is a durable methodology
  rule, not a scoped convenience.
- **last_verified_sha:** ddd0c2d3d3e79d68c6021bf9b15eaed12cc8df4a
- **risk_tags:** state-transition, seed-fixture

## The three loops, in order

1. **Developer loop.** `ruff` (lint), `mypy` (types), `pytest` (unit,
   against fake repositories/mocks). Fast, runs on every change. Proves
   the code is well-formed and individual functions behave as coded —
   nothing more.
2. **Agentic loop.** An independent review pass (a second agent, or a
   subagent with no stake in the change) checks the diff against
   intent and prior decisions before it's called done. Catches
   drift and false claims a self-review misses (see `EXP-0003`,
   `EXP-0004`).
3. **Browser QA loop.** A Playwright test (or, at minimum, a manual
   navigation) that actually renders the affected route and asserts on
   what a user would see: does the data appear, is the layout
   readable, does the auth/redirect flow terminate. This is the loop
   that catches what the other two structurally cannot — real DOM
   layout, real cross-request redirect chains, real rendered data.

## Rule

Do not report a user-facing change as verified until all three loops
have run. "Tests pass" answers loop 1 only. If loop 3 hasn't run,
say so explicitly rather than letting a green loop-1 result imply
the user outcome is confirmed — see `INV-QA-0001`.
