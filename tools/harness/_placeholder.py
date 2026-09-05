"""The ONE placeholder predicate every harness tool shares (fix 16 U2).

Two skeleton writers put the same literal mark into a fresh record for a
human to replace — `analysis.py::build_skeleton` (`TASK-NNNN.analysis.yaml`)
and `compile_experience.py` (an EXP candidate) — and two readers used to
detect it independently: `analysis.py` (case-sensitive substring) and
`verify_experience.py` (case-insensitive regex). They disagreed on case,
and `check.py` (U2) needed a third copy. One definition here, imported by
all of them, so "still a placeholder" means the same thing wherever it is
asked.

Case-sensitive, deliberately: the mark is the exact upper-case token the
skeletons write. Prose that merely talks about placeholders is not one —
`.harness/tasks/TASK-0009.analysis.yaml` says "fix 16's placeholder
detection" in its `why.statement`, and that is a finished sentence, not a
field waiting to be filled.
"""
from __future__ import annotations

from typing import Any

PLACEHOLDER_MARK = "PLACEHOLDER"


def is_placeholder(value: Any) -> bool:
    """True when `value` is a string still carrying the skeleton mark.
    Non-strings (None, lists, mappings, numbers) are never placeholders
    themselves — walk containers with `placeholder_paths`."""
    return isinstance(value, str) and PLACEHOLDER_MARK in value


def placeholder_paths(doc: Any, prefix: str = "") -> list[str]:
    """Every dotted path (`why.statement`, `impact.sites[1].reason`,
    `why.evidence[0]`) whose string leaf is still a placeholder, in
    document order. A record is complete only when this is empty."""
    found: list[str] = []
    if isinstance(doc, dict):
        for key, value in doc.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            found.extend(placeholder_paths(value, child))
    elif isinstance(doc, (list, tuple)):
        for index, value in enumerate(doc):
            found.extend(placeholder_paths(value, f"{prefix}[{index}]"))
    elif is_placeholder(doc):
        found.append(prefix)
    return found
