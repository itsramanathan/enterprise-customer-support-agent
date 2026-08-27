"""Fix 14: shared argparse `type=` validators for identity/id-shaped CLI
arguments (`--reviewer`, a task id, a risk-yaml target, a `BASE..HEAD`
range).

The defect this closes: argparse's `required=True` only checks that a
flag was PRESENT — `--reviewer ""` and `--reviewer "   "` satisfy it
identically to a real id, so an empty or whitespace-only value sails
through argparse and reaches the tool's own logic looking like ordinary
user input. `review.py` used to write that value verbatim into a task's
`gates.agentic_loop.reviewer` field — a ledger record now carrying
`reviewer: ''`, which `check.py`'s `gate_is_valid_pass` would eventually
catch, but only after the bad record was already written. The writer must
refuse before writing, not rely on a later reader to notice.

These are `type=` functions (not `choices=`, not a post-parse check) so
the refusal happens at argparse's own parsing boundary — before any
git/filesystem work runs, and with argparse's own consistent
`usage: ... error: argument --x: <message>` formatting.
"""
from __future__ import annotations

import argparse


def non_blank_id(value: str) -> str:
    """Rejects an empty or whitespace-only string; returns the value
    STRIPPED of leading/trailing whitespace. Stripping (not just
    rejecting whitespace) matters beyond validation: a caller that
    compares this value against another identity field (review.py's
    self-review check) must compare the same normalised form, or
    `--reviewer "  same-agent  "` would defeat a same-agent check that
    only strips one side."""
    stripped = value.strip()
    if not stripped:
        raise argparse.ArgumentTypeError(
            f"must be a non-empty, non-whitespace value, got {value!r}"
        )
    return stripped


def non_blank_range(value: str) -> str:
    """Same as `non_blank_id`, plus the `BASE..HEAD` shape: both sides of
    the `..` must themselves be non-blank after stripping. Does not
    resolve either side against git — that stays the caller's job
    (`git rev-parse` can fail for reasons this has no way to predict) —
    this only refuses the shapes that could never resolve to anything."""
    stripped = non_blank_id(value)
    if ".." not in stripped:
        raise argparse.ArgumentTypeError(f"must look like BASE..HEAD, got {value!r}")
    base, _, head = stripped.partition("..")
    if not base.strip() or not head.strip():
        raise argparse.ArgumentTypeError(f"must look like BASE..HEAD, got {value!r}")
    return stripped
