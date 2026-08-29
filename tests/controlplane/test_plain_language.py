"""Panel A3 — plain-language explanations for a non-engineer reader.

Covers `derive.plain_reason` (every `TaskState` produces a sentence), the
collapsible legend on `/`, and the sidecar's optional `summary_plain` /
`blocking_reason_plain` fields rendering on `/t/{id}`.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.controlplane.conftest import FixtureRepo
from tools.controlplane.derive import plain_reason
from tools.controlplane.model import FailureClass, TaskState
from tools.controlplane.server import create_app


@pytest.mark.parametrize("state", list(TaskState))
def test_plain_reason_covers_every_state(state: TaskState) -> None:
    """Every `TaskState` produces a non-empty, jargon-free sentence — never a
    KeyError and never the placeholder "Unrecognized state.\""""
    sentence = plain_reason(state, FailureClass.TEST, "src/x.py", ("developer_loop",))
    assert isinstance(sentence, str)
    assert sentence
    assert sentence != "Unrecognized state."


def test_plain_reason_stale_mentions_offending_path() -> None:
    sentence = plain_reason(TaskState.STALE, None, "docs/x.md", ())
    assert "docs/x.md" in sentence


def test_plain_reason_failed_names_gates() -> None:
    sentence = plain_reason(TaskState.FAILED, FailureClass.TEST, None, ("developer_loop",))
    assert "developer_loop" in sentence


def test_legend_present_on_index(repo: FixtureRepo) -> None:
    sha = repo.commit(files={"README.md": "seed"}, message="feat: seed")
    gates = repo.full_gates(head_sha=sha)
    repo.write_task("TASK-0001", status="verified", title="Fixture task", gates=gates, commits=[sha])
    app = create_app(factory_root=repo.root)
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    assert "<details class=\"legend\">" in resp.text
    assert "What does this mean?" in resp.text
    assert "in plain words" in resp.text
    assert "All checks passed on the current code." in resp.text


def test_subtask_plain_fields_render(repo: FixtureRepo) -> None:
    sha = repo.commit({"src/a.py": "a\n"}, message="feat: base")
    repo.write_task(
        "TASK-0030",
        status="in-progress",
        title="parent task",
        gates={},
        commits=[sha],
    )
    repo.write_yaml(
        ".harness/tasks/TASK-0030.subtasks.yaml",
        {
            "task": "TASK-0030",
            "subtasks": [
                {
                    "id": "0030.1",
                    "title": "technical title",
                    "owned_paths": ["src/"],
                    "agent": "sub-agent",
                    "model": "sonnet",
                    "status": "blocked",
                    "commits": [],
                    "blocking_reason": "waiting on infra",
                    "blocking_reason_plain": "Paused until a required service comes back online.",
                    "summary_plain": "Builds the login form.",
                }
            ],
        },
    )
    repo.commit(message="harness: subtasks sidecar")

    app = create_app(factory_root=repo.root)
    client = TestClient(app)

    resp = client.get("/t/TASK-0030")
    assert resp.status_code == 200
    assert "Builds the login form." in resp.text
    assert "Paused until a required service comes back online." in resp.text
    # the technical field is still present, just smaller
    assert "waiting on infra" in resp.text

    index_resp = client.get("/")
    assert "Paused until a required service comes back online." in index_resp.text
