"""FastAPI app for the Dark Factory control plane (design.md §7).

`create_app(factory_root, verify)` is the whole surface. Every route rebuilds
the fast-path snapshot (`snapshot.build_snapshot`) on each request — that
path is YAML + git only and is designed to stay under ~2s for a dozen tasks
(design.md §6) — and layers in whatever the slow verification engine
(`verifier.VerifierCache`) has cached so far, `unavailable` until it has run
at least once. Nothing here invokes the harness's own write-enabled check run;
`verifier.py` is the only module that touches `tools.harness.check` at all,
and it always passes the write flag as false.

HTML is `string.Template`/f-string assembly through `views/` — no jinja2
(design.md §1). JSON routes reuse `__main__._encode` so a value that could
not be determined always serializes as `{"unavailable": "<reason>"}`, never
as `null` masquerading as "known to be empty".
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from tools.controlplane import ledger, snapshot as snapshot_mod, verifier as verifier_mod
from tools.controlplane.__main__ import _encode
from tools.controlplane.model import Factory, Project, Task
from tools.controlplane.views import (
    agents as agents_view,
    attention as attention_view,
    events as events_view,
    evidence as evidence_view,
    health as health_view,
    index as index_view,
    invariants as invariants_view,
    limitations as limitations_view,
    memory as memory_view,
    project as project_view,
    runs as runs_view,
    task as task_view,
)


def _find_project(factory: Factory, project_id: str) -> Project:
    for p in factory.projects:
        if p.project_id == project_id:
            return p
    raise HTTPException(status_code=404, detail=f"no such project: {project_id}")


def _find_task(project: Project, task_id: str) -> Task:
    for t in project.tasks:
        if t.task_id == task_id:
            return t
    raise HTTPException(
        status_code=404, detail=f"no such task: {task_id} in project {project.project_id}"
    )


def create_app(factory_root: Path, verify: bool) -> FastAPI:
    """Build the app. `factory_root` is always explicit (design.md §1) — the
    repository root the control plane observes is never guessed."""
    factory_root = Path(factory_root).resolve()
    config = ledger.load_factory_config(factory_root)

    verifier_cache: verifier_mod.VerifierCache | None = None
    if verify and config.projects:
        primary = config.projects[0]
        verifier_cache = verifier_mod.VerifierCache(
            repo_root=primary.root, harness_dir=primary.harness_dir
        )

    def get_factory() -> Factory:
        verification = verifier_cache.result() if verifier_cache is not None else None
        return snapshot_mod.build_snapshot(
            repo_root=factory_root, factory_config=config, verifier=verification
        )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if verifier_cache is not None:
            verifier_cache.start_background()
        yield

    app = FastAPI(title="Dark Factory Control Plane", lifespan=_lifespan)
    app.state.factory_root = factory_root
    app.state.config = config
    app.state.verifier_cache = verifier_cache

    # --- JSON routes -----------------------------------------------------

    @app.get("/api/factory")
    def api_factory() -> JSONResponse:
        return JSONResponse(_encode(get_factory()))

    @app.get("/api/p/{pid}")
    def api_project(pid: str) -> JSONResponse:
        factory = get_factory()
        project = _find_project(factory, pid)
        return JSONResponse(_encode(project))

    @app.get("/api/p/{pid}/t/{tid}")
    def api_task(pid: str, tid: str) -> JSONResponse:
        factory = get_factory()
        project = _find_project(factory, pid)
        task = _find_task(project, tid)
        verification = snapshot_mod.verification_for(project, tid)
        return JSONResponse(_encode({"task": task, "verification": verification}))

    @app.get("/api/attention")
    def api_attention() -> JSONResponse:
        factory = get_factory()
        items = [item for p in factory.projects for item in p.attention]
        return JSONResponse(_encode(items))

    @app.get("/api/events")
    def api_events(
        project: str | None = None,
        task: str | None = None,
        agent: str | None = None,
        type: str | None = None,
        since: str | None = None,
    ) -> JSONResponse:
        factory = get_factory()
        events = events_view.filter_events(
            factory, project=project, task=task, agent=agent, type_=type, since=since
        )
        return JSONResponse(_encode(events))

    @app.get("/api/health")
    def api_health() -> JSONResponse:
        factory = get_factory()
        return JSONResponse(_encode({p.project_id: p.health for p in factory.projects}))

    # --- HTML routes -------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def html_index() -> HTMLResponse:
        return HTMLResponse(index_view.render(get_factory()))

    @app.get("/p/{pid}", response_class=HTMLResponse)
    def html_project(pid: str) -> HTMLResponse:
        factory = get_factory()
        project = _find_project(factory, pid)
        return HTMLResponse(project_view.render(factory, project))

    @app.get("/p/{pid}/t/{tid}", response_class=HTMLResponse)
    def html_task(pid: str, tid: str) -> HTMLResponse:
        factory = get_factory()
        project = _find_project(factory, pid)
        task = _find_task(project, tid)
        verification = snapshot_mod.verification_for(project, tid)
        return HTMLResponse(task_view.render(factory, project, task, verification))

    @app.get("/p/{pid}/evidence", response_class=HTMLResponse)
    def html_evidence(pid: str) -> HTMLResponse:
        factory = get_factory()
        project = _find_project(factory, pid)
        return HTMLResponse(evidence_view.render(factory, project))

    @app.get("/attention", response_class=HTMLResponse)
    def html_attention() -> HTMLResponse:
        return HTMLResponse(attention_view.render(get_factory()))

    @app.get("/agents", response_class=HTMLResponse)
    def html_agents() -> HTMLResponse:
        return HTMLResponse(agents_view.render_list(get_factory()))

    @app.get("/agents/{aid}", response_class=HTMLResponse)
    def html_agent_detail(aid: str) -> HTMLResponse:
        return HTMLResponse(agents_view.render_detail(get_factory(), aid))

    @app.get("/events", response_class=HTMLResponse)
    def html_events(
        project: str | None = None,
        task: str | None = None,
        agent: str | None = None,
        type: str | None = None,
        since: str | None = None,
    ) -> HTMLResponse:
        factory = get_factory()
        events = events_view.filter_events(
            factory, project=project, task=task, agent=agent, type_=type, since=since
        )
        filters = {"project": project, "task": task, "agent": agent, "type": type, "since": since}
        return HTMLResponse(events_view.render(factory, events, filters=filters))

    @app.get("/runs/{tid}", response_class=HTMLResponse)
    def html_run(tid: str) -> HTMLResponse:
        factory = get_factory()
        run: Any = None
        events: list[Any] = []
        for p in factory.projects:
            for r in p.runs:
                if r.task_id == tid:
                    run = r
                    events = list(p.events)
                    break
            if run is not None:
                break
        return HTMLResponse(runs_view.render(factory, tid, run, events))

    @app.get("/invariants", response_class=HTMLResponse)
    def html_invariants() -> HTMLResponse:
        return HTMLResponse(invariants_view.render(get_factory(), config))

    @app.get("/limitations", response_class=HTMLResponse)
    def html_limitations() -> HTMLResponse:
        return HTMLResponse(limitations_view.render(get_factory()))

    @app.get("/health", response_class=HTMLResponse)
    def html_health() -> HTMLResponse:
        return HTMLResponse(health_view.render(get_factory()))

    @app.get("/memory", response_class=HTMLResponse)
    def html_memory() -> HTMLResponse:
        return HTMLResponse(memory_view.render(get_factory(), config))

    return app
