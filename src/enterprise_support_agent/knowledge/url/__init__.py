"""`knowledge/url/` is a **pure-library subpackage** — no entry points, no
process `__main__`, no socket, no DB. That is a deliberate exception to
the parent package's stated posture: `src/enterprise_support_agent/
knowledge/__init__.py:1-6` says the `knowledge` package holds "Standalone
entry points that compose the Knowledge module's ports and adapters
WITHOUT importing FastAPI". `url/` holds no entry point at all; it lives
here because it is knowledge-module *domain logic* (the URL security
kernel, TASK-0014, `docs/specs/phase2-contracts.md` §14) with no adapter
dependency — every module under this subpackage does no I/O, opens no
socket, and makes no DNS lookup, so it does not belong under `adapters/`
or `ports/` either.

`canonical.py` (TASK-0014.2) is pure string/URL-structure logic.
`address_policy.py` (TASK-0014.3, owned by a separate subtask — see
`.harness/tasks/TASK-0014.subtasks.yaml`) classifies address literals,
also with no I/O. Neither imports the other.
"""
from __future__ import annotations
