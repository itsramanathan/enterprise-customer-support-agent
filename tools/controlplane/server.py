"""MVP FastAPI app for the Dark Factory control plane — three routes only:

    /              task ledger table + counters + limitations
    /t/{task_id}   task detail: gates (claim/observed), verification panel, recent events
    /api/snapshot  the whole Factory snapshot as JSON

Fast path only (`snapshot.build_snapshot`, no verifier — the slow engine is
out of scope for this cut). The snapshot is built ONCE at process start and
cached in memory (it takes ~18s over this repo); pass `?refresh=1` to any
route to force a rebuild. Plain HTML: inline `<style>`, `string.Template`/
f-strings + `html.escape`, no framework, no jinja2, no `views/` package.
"""

from __future__ import annotations

import html
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from tools.controlplane import ledger, snapshot as snapshot_mod
from tools.controlplane.__main__ import _encode
from tools.controlplane.model import Factory, Task, Unavailable

CSS = """
body{background:#0b0e12;color:#c9d1d9;font-family:"SF Mono",Menlo,Consolas,"Courier New",monospace;
font-size:13px;line-height:1.5;margin:0;padding:0 0 2rem 0}
a{color:#58a6ff;text-decoration:none} a:hover{text-decoration:underline}
.wrap{max-width:1100px;margin:0 auto;padding:1.2rem 1.5rem}
header{border-bottom:1px solid #30363d;padding:1rem 1.5rem;background:#0d1117}
header .title{font-size:1.1rem;font-weight:700;letter-spacing:.08em;color:#e6edf3}
header .stamp{color:#7d8590;margin-top:.15rem}
h1{font-size:1.05rem;color:#e6edf3;border-bottom:1px solid #21262d;padding-bottom:.35rem}
h2{font-size:.92rem;color:#e6edf3;margin-top:1.2rem}
table{border-collapse:collapse;width:100%;margin:.4rem 0 1.1rem 0}
th,td{border:1px solid #21262d;padding:.35rem .55rem;text-align:left;vertical-align:top}
th{background:#0d1117;color:#8b949e;font-size:.72rem;text-transform:uppercase}
tr:hover td{background:#10151c}
.counters{display:flex;flex-wrap:wrap;gap:.6rem;margin:.8rem 0 1.1rem 0}
.counter{border:1px solid #21262d;padding:.5rem .85rem;min-width:7rem;background:#0d1117}
.counter .n{font-size:1.3rem;font-weight:700;color:#e6edf3}
.counter .k{color:#8b949e;font-size:.72rem;text-transform:uppercase}
.box{border:1px solid #21262d;padding:.6rem .85rem;margin:.5rem 0 1rem 0;background:#0d1117}
.unavail{color:#d29922;font-style:italic}
.badge{display:inline-block;padding:0 .4rem;border-radius:3px;font-size:.72rem;font-weight:700;border:1px solid currentColor}
footer{border-top:1px solid #21262d;margin-top:2rem;padding:1rem 1.5rem;color:#8b949e}
footer ul{margin:.3rem 0 0 0;padding-left:1.1rem}
""".strip()

_STATE_COLOR = {
    "RUNNING": "#58a6ff", "VERIFYING": "#58a6ff", "AUDITING": "#58a6ff",
    "BLOCKED": "#f85149", "FAILED": "#f85149", "NEEDS_HUMAN": "#f85149",
    "STALE": "#d29922", "WAITING": "#d29922",
    "VERIFIED": "#3fb950", "SHIPPED": "#3fb950",
}


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def fmt(value: Any) -> str:
    """The one path any model value becomes text through — an `Unavailable`
    (or its JSON round-trip form) always renders with its reason attached."""
    if isinstance(value, Unavailable):
        return f"unavailable ({value.reason})"
    if isinstance(value, dict) and set(value.keys()) == {"unavailable"}:
        return f"unavailable ({value['unavailable']})"
    if hasattr(value, "value") and isinstance(getattr(value, "value"), str):
        return value.value
    if value is None:
        return "unavailable (no value recorded)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return ", ".join(fmt(v) for v in value) if value else "(none)"
    return str(value)


def cell(value: Any) -> str:
    text = fmt(value)
    if text.startswith("unavailable"):
        return f'<span class="unavail">{esc(text)}</span>'
    return esc(text)


def badge(state: Any) -> str:
    text = fmt(state)
    color = _STATE_COLOR.get(text, "#7d8590")
    return f'<span class="badge" style="color:{color}">{esc(text)}</span>'


def table(headers: list[str], rows: list[list[str]], *, empty: str = "(none)") -> str:
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    if not rows:
        body = f'<tr><td colspan="{max(len(headers), 1)}" class="unavail">{esc(empty)}</td></tr>'
    else:
        body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def page(*, title: str, factory: Factory, body: str) -> str:
    limitations = "".join(f"<li>{esc(fmt(getattr(lim, 'title', lim)))}</li>" for lim in factory.limitations)
    return f"""<title>{esc(title)}</title>
<style>{CSS}</style>
<header>
  <div class="title">DARK FACTORY</div>
  <div class="stamp">as of {esc(fmt(factory.as_of))}</div>
</header>
<div class="wrap">
{body}
</div>
<footer>
  <div>Known limitations (never hidden):</div>
  <ul>{limitations}</ul>
</footer>
"""


def _find_task(factory: Factory, task_id: str) -> tuple[Any, Task]:
    for p in factory.projects:
        for t in p.tasks:
            if t.task_id == task_id:
                return p, t
    raise HTTPException(status_code=404, detail=f"no such task: {task_id}")


# --- pages ----------------------------------------------------------------


def render_index(factory: Factory) -> str:
    all_tasks = [(p, t) for p in factory.projects for t in p.tasks]
    counters = {
        "tasks": len(all_tasks),
        "running": sum(1 for _p, t in all_tasks if fmt(t.status_derived) == "RUNNING"),
        "blocked": sum(1 for _p, t in all_tasks if fmt(t.status_derived) == "BLOCKED"),
        "stale": sum(1 for _p, t in all_tasks if fmt(t.status_derived) == "STALE"),
        "needs_human": sum(1 for _p, t in all_tasks if fmt(t.status_derived) == "NEEDS_HUMAN"),
        "verified/shipped": sum(
            1 for _p, t in all_tasks if fmt(t.status_derived) in ("VERIFIED", "SHIPPED")
        ),
    }
    counter_html = "".join(
        f'<div class="counter"><div class="n">{v}</div><div class="k">{esc(k)}</div></div>'
        for k, v in counters.items()
    )

    rows = [
        [
            f'<a href="/t/{esc(t.task_id)}">{esc(t.task_id)}</a>',
            esc(fmt(t.title)),
            cell(t.status_claim),
            badge(t.status_derived),
            cell(t.verified_commit),
            cell(t.last_activity),
            cell(t.blocking_reason),
        ]
        for _p, t in all_tasks
    ]
    ledger_table = table(
        ["id", "title", "claim", "derived", "verified sha", "last activity", "blocking reason"],
        rows,
    )

    body = f"""
<h1>Task ledger</h1>
<div class="counters">{counter_html}</div>
{ledger_table}
""".strip()
    return page(title="DARK FACTORY", factory=factory, body=body)


def render_task(factory: Factory, task_id: str) -> str:
    project, task = _find_task(factory, task_id)
    verification = snapshot_mod.verification_for(project, task_id)

    gate_rows = [
        [
            esc(g.name) + ("" if g.required else ' <span class="unavail">(not required)</span>'),
            cell(g.status_claim if g.status_claim is not None else "unavailable (no status recorded)"),
            "FRESH" if g.fresh is True else "STALE" if g.fresh is False else "unavailable",
        ]
        for g in task.gates
    ]
    gates_table = table(["gate", "claim", "observed freshness"], gate_rows)

    events = [e for e in project.events if e.task_id == task_id][-25:]
    event_rows = [
        [cell(e.timestamp), esc(e.event_type), esc(e.provenance_kind.value), esc(e.source)]
        for e in reversed(events)
    ]
    events_table = table(["timestamp", "type", "kind", "source"], event_rows)

    color = {"FRESH": "#3fb950", "STALE": "#d29922", "BROKEN": "#f85149", "NONE": "#7d8590"}.get(
        verification.status, "#7d8590"
    )

    body = f"""
<h1>{esc(task.task_id)} — {esc(fmt(task.title))}</h1>
<div class="box">
  <div>claim {cell(task.status_claim)} — derived {badge(task.status_derived)}</div>
  <div>{esc(task.derived_reason)}</div>
</div>

<h2>Verification</h2>
<div class="box">
  <div>status: <span class="badge" style="color:{color}">{esc(verification.status)}</span></div>
  <div>current HEAD: {cell(verification.current_head)}</div>
  <div>verified sha: {cell(verification.verified_sha)}</div>
  <div>reason: {esc(verification.reason)}</div>
</div>

<h2>Gates (claim / observed)</h2>
{gates_table}

<h2>Recent events</h2>
{events_table}
""".strip()
    return page(title=f"{task.task_id} — DARK FACTORY", factory=factory, body=body)


# --- app --------------------------------------------------------------


class _SnapshotCache:
    """Build once at start (~18s over this repo), cache in memory. `refresh()`
    forces a rebuild — wired to `?refresh=1` on every route."""

    def __init__(self, *, factory_root: Path) -> None:
        self.factory_root = factory_root
        self.config = ledger.load_factory_config(factory_root)
        self._lock = threading.Lock()
        self._factory: Factory | None = None

    def get(self, *, refresh: bool = False) -> Factory:
        with self._lock:
            if self._factory is not None and not refresh:
                return self._factory
        factory = snapshot_mod.build_snapshot(repo_root=self.factory_root, factory_config=self.config)
        with self._lock:
            self._factory = factory
        return factory


def create_app(factory_root: Path, verify: bool = False) -> FastAPI:
    """`verify` is accepted for CLI-flag compatibility but ignored — the MVP
    skips the slow verification engine entirely (fast path only)."""
    factory_root = Path(factory_root).resolve()
    cache = _SnapshotCache(factory_root=factory_root)
    # Build once at start rather than lazily on first request.
    cache.get()

    app = FastAPI(title="Dark Factory Control Plane (MVP)")

    def _refresh(request: Request) -> bool:
        return request.query_params.get("refresh") == "1"

    @app.get("/", response_class=HTMLResponse)
    def html_index(request: Request) -> HTMLResponse:
        factory = cache.get(refresh=_refresh(request))
        return HTMLResponse(render_index(factory))

    @app.get("/t/{task_id}", response_class=HTMLResponse)
    def html_task(task_id: str, request: Request) -> HTMLResponse:
        factory = cache.get(refresh=_refresh(request))
        return HTMLResponse(render_task(factory, task_id))

    @app.get("/api/snapshot")
    def api_snapshot(request: Request) -> JSONResponse:
        factory = cache.get(refresh=_refresh(request))
        return JSONResponse(_encode(factory))

    return app
