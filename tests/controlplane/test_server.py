"""MVP smoke tests: `/`, `/t/{task_id}`, `/api/snapshot` all return 200 over
a real fixture repo."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tools.controlplane.server import create_app


@pytest.fixture
def app_client(repo: Any) -> TestClient:
    c1 = repo.commit(files={"README.md": "seed"}, message="feat: seed")
    gates = repo.full_gates(head_sha=c1)
    repo.write_task("TASK-0001", status="verified", title="Fixture task", gates=gates, commits=[c1])
    app = create_app(factory_root=repo.root)
    return TestClient(app)


def test_index_returns_200(app_client: TestClient) -> None:
    resp = app_client.get("/")
    assert resp.status_code == 200
    assert "TASK-0001" in resp.text


def test_task_detail_returns_200(app_client: TestClient) -> None:
    resp = app_client.get("/t/TASK-0001")
    assert resp.status_code == 200
    assert "TASK-0001" in resp.text


def test_api_snapshot_returns_200(app_client: TestClient) -> None:
    resp = app_client.get("/api/snapshot")
    assert resp.status_code == 200
    data = resp.json()
    task_ids = {t["task_id"] for p in data["projects"] for t in p["tasks"]}
    assert "TASK-0001" in task_ids


def test_meta_refresh_present_on_index_and_task(app_client: TestClient) -> None:
    resp = app_client.get("/")
    assert '<meta http-equiv="refresh" content="30">' in resp.text
    resp2 = app_client.get("/t/TASK-0001")
    assert '<meta http-equiv="refresh" content="30">' in resp2.text


def test_watch_check_rebuilds_when_head_moves(repo: Any) -> None:
    """The auto-refresh watcher's periodic check, called directly (not via
    the background thread, so the test does not depend on timing): a new
    commit changes the (HEAD, `.harness/` mtime) key, so the next
    `check_for_changes()` call rebuilds the snapshot in place."""
    c1 = repo.commit(files={"README.md": "seed"}, message="feat: seed")
    gates = repo.full_gates(head_sha=c1)
    repo.write_task("TASK-0001", status="verified", title="Fixture task", gates=gates, commits=[c1])
    app = create_app(factory_root=repo.root, watch_interval=0)
    cache = app.state.snapshot_cache

    first = cache.get()
    first_head = first.projects[0].current_head
    first_as_of = first.as_of

    # No change yet: the watcher's check must not rebuild.
    assert cache.check_for_changes() is False

    repo.commit(files={"NEW.md": "a new file"}, message="feat: add new file")

    changed = cache.check_for_changes()
    assert changed is True

    second = cache.get()
    assert second.projects[0].current_head != first_head
    assert second.as_of != first_as_of
