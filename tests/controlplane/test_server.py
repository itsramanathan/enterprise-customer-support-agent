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
