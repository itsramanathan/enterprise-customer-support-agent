# Adversarial review of the harness rebuild

`adversarial-review.md` is the full record of an independent review of the
harness, run across two rounds in August 2026, plus its re-probe verdict. The
probe scripts beside it (`probe_gate.py`, `probe_i2.py`) are the executable
attacks it used and can be re-run.

## Why this is kept

The fixes are in the code; the reasoning that produced them is only here. More
importantly, this is the record of what the harness could NOT catch and where
its boundaries honestly sit — which the passing checks do not tell you.

The headline finding is worth reading before trusting a clean report. In the
first round the harness reported zero findings while `check.py` executed zero
proofs: a `proof_kind` branch treated a proof file's existence as the proof
itself. Every automated gate was green over a validator that verified nothing.
The reviewer's verdict then was that the clean report was "guaranteed by
construction"; after the fixes it was "substantially earned, and I say that as
the reviewer who called the last one structural."

## Boundaries that remain open, deliberately

- **R2** — the maximal forgery (full provenance, correct recomputed diff hash,
  an invented but distinct reviewer id) still passes. `review.py` documents this
  as its honest limit; it raises the cost of a forged verdict, it does not make
  one impossible.
- **E1 / E3** — the atomicity checker does not follow a read-then-write split
  across a helper call, and does not track cross-table hazards. E3 matters most:
  it is the exact shape of the original `publish_draft_config` defect.
- **NewType erasure** — the raw-corpus substitution guard is a mypy error, not a
  runtime one. CI type-checks `tests/`, so it is enforced there; a runtime caller
  could still bypass it.

Stated boundaries, not silent gaps. That distinction is the difference between a
weak check and an honest one.
