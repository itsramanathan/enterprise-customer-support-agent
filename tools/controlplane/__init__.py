"""Dark Factory control plane — a read-only observer over the `.harness/` ledger.

This package NEVER writes to `.harness/`. It loads records, asks git
questions, and (in `verifier.py`) calls `tools.harness.check.run_all` with
`write=False`; no writer from `tools.harness` is imported anywhere under this
package, and `tests/controlplane/test_no_writes.py` enforces both halves of
that mechanically. See `docs/controlplane/design.md` for the full design.
"""
