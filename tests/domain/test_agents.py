"""Agent lifecycle state machine (spec §4's last rule, revision amending
commit 291e15a). `agents.status` is normally *derived* (no
active_version_id -> draft; set -> published), and the spec now
enumerates four transitions on top of that: draft->published,
draft->archived, published->archived, archived->draft (restore).
"Anything else -> 409" applies to everything not in that list — e.g.
published->draft or archived->published directly.

draft->archived was originally missing from the enumerated list (slice 2
read that literally and 409'd it), but the spec was amended: abandoning
a never-published agent is ordinary, the UI offers archive on every row,
and refusing it would 409 in the browser for a user who just changed
their mind. It is explicitly allowed now.
"""
from __future__ import annotations

import pytest

from enterprise_support_agent.domain.agents import AgentTransitionError, apply_transition


def test_draft_to_published_is_allowed() -> None:
    assert apply_transition("draft", "published") == "published"


def test_published_to_archived_is_allowed() -> None:
    assert apply_transition("published", "archived") == "archived"


def test_archived_to_draft_is_allowed_as_restore() -> None:
    assert apply_transition("archived", "draft") == "draft"


def test_draft_to_archived_is_allowed() -> None:
    # Amended by commit 291e15a: abandoning a never-published agent is
    # ordinary, and the UI offers archive on every row.
    assert apply_transition("draft", "archived") == "archived"


def test_published_to_draft_directly_raises() -> None:
    with pytest.raises(AgentTransitionError):
        apply_transition("published", "draft")


def test_archived_to_published_raises() -> None:
    with pytest.raises(AgentTransitionError):
        apply_transition("archived", "published")


def test_same_status_transition_raises() -> None:
    with pytest.raises(AgentTransitionError):
        apply_transition("draft", "draft")


def test_unknown_status_raises() -> None:
    with pytest.raises(AgentTransitionError):
        apply_transition("bogus", "draft")
