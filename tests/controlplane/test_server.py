"""design.md §8, §7 — the FastAPI server: every route 200, JSON/HTML twins
agree, loopback by default, honest `unavailable` rendering, no writes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tools.controlplane.__main__ import build_parser
from tools.controlplane.server import create_app


def _seed(repo: Any) -> None:
    """One STALE-ish task (claims verified, gates present, no fresh sha match)
    and one plain in-progress task with no gates at all — enough surface for
    every view to have something to render, and enough absence for
    `unavailable` to show up honestly."""
    c1 = repo.commit(files={"README.md": "seed"}, message="feat: seed")
    gates = repo.full_gates(head_sha=c1)
    repo.write_task(
        "TASK-0001",
        status="verified",
        title="Fixture task one",
        gates=gates,
        commits=[c1],
    )
    c2 = repo.commit(files={"README.md": "seed2"}, message="feat: more work")
    repo.write_task(
        "TASK-0002",
        status="in-progress",
        title="Fixture task two",
        gates={},
        commits=[c2],
        agent="",
    )
    repo.branch("main")
    repo.commit(message="fixture: settle ledger")


@pytest.fixture
def app_client(repo: Any) -> TestClient:
    _seed(repo)
    app = create_app(factory_root=repo.root, verify=False)
    return TestClient(app)


PROJECT_ID = "repo"  # basename of the fixture repo dir — see FactoryConfig fallback


def test_every_route_returns_200(app_client: TestClient) -> None:
    routes = [
        "/",
        "/api/factory",
        f"/p/{PROJECT_ID}",
        f"/api/p/{PROJECT_ID}",
        f"/p/{PROJECT_ID}/t/TASK-0001",
        f"/api/p/{PROJECT_ID}/t/TASK-0001",
        f"/p/{PROJECT_ID}/t/TASK-0002",
        f"/p/{PROJECT_ID}/evidence",
        "/attention",
        "/api/attention",
        "/agents",
        "/events",
        "/api/events",
        "/events?project=repo&task=TASK-0001&agent=fixture-implementer&type=commit.created",
        "/runs/TASK-0001",
        "/invariants",
        "/limitations",
        "/health",
        "/api/health",
        "/memory",
    ]
    for route in routes:
        resp = app_client.get(route)
        assert resp.status_code == 200, f"{route} -> {resp.status_code}: {resp.text[:300]}"


def test_agent_detail_route_200(app_client: TestClient) -> None:
    resp = app_client.get("/api/factory")
    data = resp.json()
    agents = data["projects"][0]["agents"]
    assert agents, "fixture must produce at least one agent"
    aid = agents[0]["agent_id"]
    resp = app_client.get(f"/agents/{aid}")
    assert resp.status_code == 200


def test_unknown_project_and_task_are_404(app_client: TestClient) -> None:
    assert app_client.get("/p/does-not-exist").status_code == 404
    assert app_client.get(f"/p/{PROJECT_ID}/t/TASK-9999").status_code == 404


def test_json_and_html_carry_the_same_task_ids_and_states(app_client: TestClient) -> None:
    factory_json = app_client.get("/api/factory").json()
    index_html = app_client.get("/").text

    proj = factory_json["projects"][0]
    task_ids = {t["task_id"] for t in proj["tasks"]}
    assert task_ids == {"TASK-0001", "TASK-0002"}
    for task in proj["tasks"]:
        assert task["task_id"] in index_html
        assert task["status_derived"] in index_html

    project_json = app_client.get(f"/api/p/{PROJECT_ID}").json()
    project_html = app_client.get(f"/p/{PROJECT_ID}").text
    for task in project_json["tasks"]:
        assert task["task_id"] in project_html

    task_detail_json = app_client.get(f"/api/p/{PROJECT_ID}/t/TASK-0001").json()
    task_detail_html = app_client.get(f"/p/{PROJECT_ID}/t/TASK-0001").text
    assert task_detail_json["task"]["task_id"] in task_detail_html
    assert task_detail_json["task"]["status_derived"] in task_detail_html
    assert task_detail_json["verification"]["status"] in task_detail_html


def test_default_host_is_loopback() -> None:
    args = build_parser().parse_args(["--once", "--json"])
    assert args.host == "127.0.0.1"
    assert args.port == 8765


def test_unavailable_is_rendered_never_fabricated(app_client: TestClient) -> None:
    task_json = app_client.get(f"/api/p/{PROJECT_ID}/t/TASK-0002").json()
    # TASK-0002 has no gates recorded at all, so verified_commit must say why,
    # not silently print something that looks like a sha.
    assert "unavailable" in str(task_json["task"]["verified_commit"]).lower() or isinstance(
        task_json["task"]["verified_commit"], dict
    )

    factory_json = app_client.get("/api/factory").json()
    agents = factory_json["projects"][0]["agents"]
    assert agents
    # v1 has no agent telemetry (design.md §2) — every agent must say so.
    assert agents[0]["model"] == {"unavailable": "no agent telemetry in v1"}

    task_html = app_client.get(f"/p/{PROJECT_ID}/t/TASK-0002").text
    assert "unavailable" in task_html.lower()


def test_no_write_true_in_server_or_views() -> None:
    package = Path(__file__).resolve().parents[2] / "tools" / "controlplane"
    for path in list((package / "views").rglob("*.py")) + [package / "server.py"]:
        text = path.read_text(encoding="utf-8")
        assert "write=True" not in text.replace(" ", ""), path
