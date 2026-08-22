"""Agent lifecycle state machine (spec §4's last rule, literal reading):
`agents.status` is normally *derived* (no active_version_id -> draft; set
-> published), but the explicit transitions the spec enumerates are
draft->published, published->archived, archived->draft (restore).
"Anything else -> 409" is read literally: archiving a never-published
(draft) agent is not one of the three enumerated edges, so it is illegal
here too (flagged as a spec gap in the delivery report, not silently
allowed).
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


def test_draft_to_archived_is_not_an_enumerated_edge_and_raises() -> None:
    with pytest.raises(AgentTransitionError):
        apply_transition("draft", "archived")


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
