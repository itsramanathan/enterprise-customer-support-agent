"""Bind a Python-tool proof/gate command to the interpreter the harness
itself runs under, instead of letting it resolve through the caller's
shell PATH.

Why this exists (HAR-005): `proof.command` and gate dev-loop commands are
recorded as bare tool invocations (`pytest -q <path>`, `mypy src`, or
gate.py's own `["python3", "-m", "pytest", "-q"]`). A bare tool name — and
`python3`/`python` themselves — resolve through PATH to whatever
interpreter happens to be first in the CALLING shell, which may not be the
interpreter `pip install -e '.[dev]'` put the dev dependencies into. So a
proof's pass/fail becomes a fact about the calling shell's PATH, not about
the code: the exact reproduction was a test that imports mypy at runtime,
passing under anaconda's `pytest` (mypy installed there) and failing under
a framework-build `pytest` (mypy absent), both invoked identically via the
recorded `proof.command`. `python3 -m pytest` is NOT sufficient either —
`python3` also resolves through PATH. Only `sys.executable`, the
interpreter THIS process is itself running under, is genuinely bound.

`bind_to_interpreter` is for tools/harness/check.py specifically: check.py
has to recover an interpreter from a `proof.command` STRING someone else
recorded, which is a parsing problem — hence the regex rewriter.
tools/harness/gate.py's BACKEND_DEV_LOOP_COMMANDS had the same exposure
(`["python3", "-m", "pytest", "-q"]`) but a different shape of problem: it
is a list gate.py builds itself, so there was never an interpreter to
recover — gate.py binds directly to `sys.executable` at the constant's
definition, no rewriter involved (see that file's comment). What IS shared
between the two is `interpreter_provenance()` below: the evidence format
both sides stamp onto a passing claim, so a reader can tell which
interpreter actually ran it regardless of which tool wrote the record.
"""

from __future__ import annotations

import re
import shlex
import sys

# Extend deliberately, not append-only-as-you-find-them: a Python tool NOT
# listed here that still looks like a bare invocation is exactly what
# check.py's proof.non_hermetic_command finding surfaces, so a gap in this
# set becomes visible rather than silently executing PATH-resolved.
HERMETIC_PYTHON_TOOLS: tuple[str, ...] = ("pytest", "mypy")


def bind_to_interpreter(command: str) -> tuple[str, bool]:
    """Rewrite a bare Python-tool invocation — or a PATH-resolved
    `python3 -m <tool>` / `python -m <tool>` — to run under
    `sys.executable`. Returns (possibly-rewritten command, whether a
    rewrite happened).

    Only the LEADING invocation (after stripping whitespace) is matched —
    every recorded command in this repo is either a bare tool call or a
    `python3 -m tool` call at the start of the string, never buried after
    a `cd x &&` prefix (those are node/playwright commands, a different
    case entirely, and are returned unchanged below). `python3 -m pytest`
    is NOT sufficient on its own: `python3` is itself PATH-resolved. Only
    `sys.executable` names the interpreter actually running, which is the
    one `pip install -e '.[dev]'` populated.

    Non-Python commands (e.g. `npx playwright test`) are returned
    unchanged — binding a Python interpreter to a node tool would be a
    worse defect than the one being fixed."""
    stripped = command.lstrip()
    prefix = command[: len(command) - len(stripped)]
    for tool in HERMETIC_PYTHON_TOOLS:
        if re.match(rf"{tool}\b", stripped):
            rest = stripped[len(tool):]
            return f"{prefix}{shlex.quote(sys.executable)} -m {tool}{rest}", True
        # `python3 -m pytest ...` / `python -m mypy ...`: bind the
        # interpreter, keep the rest of the invocation verbatim.
        m = re.match(rf"python[0-9.]*\s+-m\s+{tool}\b", stripped)
        if m:
            rest = stripped[m.end() - len(tool):]
            return f"{prefix}{shlex.quote(sys.executable)} -m {rest}", True
    return command, False


def interpreter_provenance() -> dict[str, str]:
    """What actually ran the command, for evidence — the execution-
    environment analogue of base_sha/tree_clean: a passing claim is
    incomplete without saying what ran it. A future reader must be able to
    tell whether a passing claim was made under a different interpreter
    than theirs."""
    return {"interpreter": sys.executable, "python_version": sys.version.split()[0]}
