"""Agent lifecycle state machine (spec §4's last rule).

`agents.status` is normally *derived*: no `active_version_id` -> draft,
one set -> published, explicit archive -> archived. The spec enumerates
exactly three transitions on top of that — draft->published,
published->archived, archived->draft (restore) — and says "anything else
-> 409". Read literally, that means archiving a never-published (draft)
agent is not a legal transition either, since it is not one of the three
enumerated edges; that reading is a spec gap, flagged in the delivery
report rather than resolved by silently widening the state machine.

`draft -> published` is reached only through the config-publish endpoint
(spec §4), which uses this same edge internally; the agent-mutation PATCH
route never accepts "published" as a target.

Restore (`archived -> draft`) is the one edge that visibly conflicts with
the derivation rule: an agent that was published before being archived
still has `active_version_id` set, which the derivation rule alone would
read back as "published". Restore is read as *re-deriving* status from
`active_version_id` after clearing the archived flag, so a
previously-published, now-restored agent immediately reports as
"published" again if it still has an active version, and "draft"
otherwise — never as a bare literal "draft" write. See
`domain.agents.derive_status`.
"""
from __future__ import annotations

import uuid

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"published"},
    "published": {"archived"},
    "archived": {"draft"},
}


class AgentTransitionError(Exception):
    """Raised for any lifecycle transition not in the allowed state
    machine. Routes catch this and surface it as 409 `conflict`."""


def apply_transition(current_status: str, target_status: str) -> str:
    """Validates `current_status -> target_status` against the three
    enumerated edges. Raises `AgentTransitionError` for anything else,
    including a same-status no-op and an unrecognized status string."""
    allowed = _ALLOWED_TRANSITIONS.get(current_status)
    if allowed is None or target_status not in allowed:
        raise AgentTransitionError(f"Cannot transition agent from {current_status!r} to {target_status!r}.")
    return target_status


def derive_status(active_version_id: uuid.UUID | None, *, archived: bool) -> str:
    """The derivation rule (spec §4): explicit archive wins, otherwise
    status follows whether an active published version exists."""
    if archived:
        return "archived"
    return "published" if active_version_id is not None else "draft"
