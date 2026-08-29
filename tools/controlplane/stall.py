"""Stall detection — pure functions over already-parsed timestamps.

A `running` subtask, or a task claimed `in-progress`/`gated`, whose latest
OBSERVED activity is older than a threshold is flagged `stalled: True`.
"Latest observed activity" is a caller-assembled max of a few different
signals (see `subtasks.py` and `snapshot.py` for what each one feeds in
here); this module only compares already-parsed datetimes, so it is
exhaustively unit-testable without a git fixture repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from tools.controlplane.model import MaybeStr, Unavailable

# design.md doesn't fix a number; the control-plane team message settled on
# 45 minutes as a default that's clearly longer than any real gate run.
DEFAULT_STALL_MINUTES = 45.0


def parse_timestamp(value: str | None) -> datetime | None:
    """Best-effort ISO-8601 parse. `None` on anything that doesn't parse —
    an unparseable timestamp must not crash the snapshot, only be absent
    from the max() this feeds into."""
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def latest_of(*values: str | float | int | datetime | None) -> datetime | None:
    """The max of several timestamps in mixed representations.

    Accepts ISO-8601 strings, POSIX mtimes (`int`/`float`), already-parsed
    `datetime`s, or `None` (silently ignored) — one call site can mix a git
    commit date, a YAML field, and a filesystem mtime without normalizing
    them itself.
    """
    parsed: list[datetime] = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, datetime):
            parsed.append(value if value.tzinfo else value.replace(tzinfo=timezone.utc))
        elif isinstance(value, (int, float)):
            parsed.append(datetime.fromtimestamp(value, tz=timezone.utc))
        elif isinstance(value, str):
            dt = parse_timestamp(value)
            if dt is not None:
                parsed.append(dt)
    return max(parsed) if parsed else None


def format_duration(delta_seconds: float) -> str:
    """`"1h 12m"`-style duration text, minute resolution."""
    total_minutes = int(max(delta_seconds, 0) // 60)
    if total_minutes < 1:
        return "<1m"
    days, rem_minutes = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rem_minutes, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


@dataclass(frozen=True)
class StallStatus:
    stalled: bool
    stalled_for: MaybeStr


def evaluate_stall(
    *,
    latest_activity: datetime | None,
    now: datetime,
    stall_minutes: float,
    applicable: bool,
    unavailable_reason: str = "no observable activity signal for this record",
) -> StallStatus:
    """`applicable` is the claim gate (`running` / `in-progress` / `gated`):
    a record not in one of those claims is never `stalled`, no matter how
    old its last observed activity is — this is a "the agent looks stopped"
    signal, not a general staleness one."""
    if not applicable:
        return StallStatus(
            stalled=False, stalled_for=Unavailable("not in a running/in-progress state")
        )
    if latest_activity is None:
        return StallStatus(stalled=False, stalled_for=Unavailable(unavailable_reason))
    age_seconds = (now - latest_activity).total_seconds()
    if age_seconds < stall_minutes * 60:
        return StallStatus(stalled=False, stalled_for=Unavailable("activity within stall window"))
    return StallStatus(stalled=True, stalled_for=format_duration(age_seconds))
