"""Agent lifecycle state machine (spec §4's last rule, as amended by
commit 291e15a).

`agents.status` is normally *derived*: no `active_version_id` -> draft,
one set -> published, explicit archive -> archived. The spec enumerates
four transitions on top of that — draft->published, draft->archived,
published->archived, archived->draft (restore) — and says "anything else
-> 409" for the rest (e.g. published->draft or archived->published
directly).

`draft->archived` was originally missing from that list (slice 2 read
the omission literally and 409'd it), but the spec was amended: abandoning
a never-published agent is an ordinary thing to do, the UI offers archive
on every row, and refusing it would 409 in the browser for a user who
simply changed their mind.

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
`domain.agents.derive_status`. This is precisely why archive/restore of
an agent with `active_version_id` set is admin-gated in the route layer
(spec §3's amended role matrix): it has the same production impact as
publish/unpublish, just reached through a different verb.
"""
from __future__ import annotations

import uuid

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"published", "archived"},
    "published": {"archived"},
    "archived": {"draft"},
}


class AgentTransitionError(Exception):
    """Raised for any lifecycle transition not in the allowed state
    machine. Routes catch this and surface it as 409 `conflict`."""


def apply_transition(current_status: str, target_status: str) -> str:
    """Validates `current_status -> target_status` against the four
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
