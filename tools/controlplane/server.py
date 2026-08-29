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
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from tools.controlplane import gitview, ledger, snapshot as snapshot_mod, stall
from tools.controlplane.__main__ import _encode
from tools.controlplane.derive import plain_reason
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
.plain{color:#8b949e}
.small{font-size:.78rem;color:#7d8590}
details.legend{border:1px solid #21262d;background:#0d1117;padding:.5rem .85rem;margin:.5rem 0 1rem 0}
details.legend summary{cursor:pointer;color:#e6edf3;font-weight:700}
details.legend dl{margin:.6rem 0 0 0}
details.legend dt{font-weight:700;color:#e6edf3;margin-top:.4rem}
details.legend dd{margin:0 0 0 1rem;color:#8b949e}
""".strip()

_STATE_COLOR = {
    "RUNNING": "#58a6ff", "VERIFYING": "#58a6ff", "AUDITING": "#58a6ff",
    "BLOCKED": "#f85149", "FAILED": "#f85149", "NEEDS_HUMAN": "#f85149",
    "STALE": "#d29922", "WAITING": "#d29922", "STALLED": "#f85149",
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


def _stamp(factory: Factory, cache: "_SnapshotCache") -> str:
    """`as of <UTC time> · HEAD <short sha> · next check ≤10s`, with
    `· rebuilding…` appended while a watcher-triggered rebuild is in flight."""
    head_sha = cache.current_head_sha()
    short_sha = esc(head_sha[:7]) if head_sha else "unavailable"
    interval = cache.watch_interval
    check_text = f"next check ≤{int(interval)}s" if interval > 0 else "watch disabled"
    rebuilding_text = " · rebuilding…" if cache.rebuilding else ""
    return (
        f"as of {esc(fmt(factory.as_of))} · HEAD {short_sha} · {check_text}{rebuilding_text}"
    )


def page(*, title: str, factory: Factory, body: str, cache: "_SnapshotCache") -> str:
    limitations = "".join(f"<li>{esc(fmt(getattr(lim, 'title', lim)))}</li>" for lim in factory.limitations)
    return f"""<title>{esc(title)}</title>
<meta http-equiv="refresh" content="30">
<style>{CSS}</style>
<header>
  <div class="title">DARK FACTORY</div>
  <div class="stamp">{_stamp(factory, cache)}</div>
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


def _plain_for_task(task: Task) -> str:
    failure_class = task.failure.failure_class if task.failure is not None else None
    return plain_reason(
        task.status_derived,
        failure_class,
        task.offending_path,
        task.affected_gates,
    )


_GATE_PLAIN: dict[str, str] = {
    "developer_loop": "automated tests + type checks",
    "agentic_loop": "independent code review by another agent",
    "browser_qa": "real browser run of the user journey",
}

_LEGEND = """
<details class="legend">
  <summary>What does this mean?</summary>
  <div>Column headings: <b>claim</b> = what the record says. <b>derived</b> = what
  the panel worked out from git and the checks. <b>verified sha</b> = the code
  version that passed all checks.</div>
  <dl>
    <dt>PLANNED</dt><dd>Written down, not started.</dd>
    <dt>READY</dt><dd>Ready to start.</dd>
    <dt>RUNNING / WAITING</dt><dd>Being worked on; no checks run yet.</dd>
    <dt>VERIFYING</dt><dd>Checks are running.</dd>
    <dt>AUDITING</dt><dd>A reviewer is looking at it.</dd>
    <dt>VERIFIED</dt><dd>All checks passed on the current code.</dd>
    <dt>STALE</dt><dd>Checks passed earlier, but files changed afterwards, so
    the checks must run again before we trust it.</dd>
    <dt>SHIPPED</dt><dd>Checked and merged to the main branch.</dd>
    <dt>FAILED</dt><dd>A check failed.</dd>
    <dt>BLOCKED</dt><dd>Stopped — something outside the code is missing (e.g.
    a service or a decision).</dd>
    <dt>NEEDS_HUMAN</dt><dd>Needs a decision from a person.</dd>
    <dt>ABANDONED</dt><dd>Dropped on purpose.</dd>
  </dl>
</details>
""".strip()


# --- pages ----------------------------------------------------------------


def _attention_strip(factory: Factory) -> str:
    lines: list[str] = []
    for project in factory.projects:
        subtasks_by_key = {
            f"{t.task_id}.{s.subtask_id}": s for t in project.tasks for s in t.subtasks
        }
        for item in project.attention:
            needs = fmt(item.decision_required)
            sub = subtasks_by_key.get(fmt(item.task_id))
            plain = sub.blocking_reason_plain if sub is not None else None
            if isinstance(plain, str):
                needs_html = f'{esc(plain)} <span class="small">({esc(needs)})</span>'
            else:
                needs_html = esc(needs)
            lines.append(
                f'<div>{esc(fmt(item.task_id))} — {esc(item.what_happened)} '
                f'— <b>needs:</b> {needs_html}</div>'
            )
        for task in project.tasks:
            if task.stalled and isinstance(task.stalled_for, str):
                lines.append(
                    f'<div>&#x26A0; {esc(task.task_id)} — no activity for '
                    f'{esc(task.stalled_for)} — agent may have stopped; '
                    f'<b>needs:</b> check the agent / re-dispatch</div>'
                )
            if task.record_uncommitted and isinstance(task.record_uncommitted_note, str):
                lines.append(
                    f'<div>&#x26A0; {esc(task.task_id)} — {esc(task.record_uncommitted_note)}</div>'
                )
            for sub in task.subtasks:
                if sub.stalled and isinstance(sub.stalled_for, str):
                    lines.append(
                        f'<div>&#x26A0; {esc(task.task_id)}.{esc(sub.subtask_id)} — no activity '
                        f'for {esc(sub.stalled_for)} — agent may have stopped; '
                        f'<b>needs:</b> check the agent / re-dispatch</div>'
                    )
    if not lines:
        return '<div class="box">nothing needs attention</div>'
    return '<div class="box">' + "".join(lines) + "</div>"


def render_index(factory: Factory, *, cache: "_SnapshotCache") -> str:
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

    def _subtasks_cell(t: Task) -> str:
        if not t.subtasks:
            return "-"
        done = sum(1 for s in t.subtasks if s.status_claim == "done")
        total = len(t.subtasks)
        blocked = sum(1 for s in t.subtasks if s.status_claim in ("blocked", "failed"))
        text = f"{done}/{total}"
        if blocked:
            text += f" &#x26A0; {blocked} blocked/failed"
        return text

    def _stalled_cell(t: Task) -> str:
        if not t.stalled:
            return "-"
        suffix = f" ({esc(fmt(t.stalled_for))})" if isinstance(t.stalled_for, str) else ""
        return badge("STALLED") + suffix

    rows = [
        [
            f'<a href="/t/{esc(t.task_id)}">{esc(t.task_id)}</a>',
            esc(fmt(t.title)),
            cell(t.status_claim),
            badge(t.status_derived),
            f'<span class="plain">{esc(_plain_for_task(t))}</span>',
            cell(t.verified_commit),
            cell(t.last_activity),
            cell(t.blocking_reason),
            cell(t.source_worktree),
            cell(t.branch),
            _subtasks_cell(t),
            _stalled_cell(t),
        ]
        for _p, t in all_tasks
    ]
    ledger_table = table(
        [
            "id", "title", "claim", "derived", "in plain words", "verified sha",
            "last activity", "blocking reason", "worktree", "branch", "subtasks", "stalled",
        ],
        rows,
    )

    body = f"""
{_LEGEND}

<h1>Attention</h1>
{_attention_strip(factory)}

<h1>Task ledger</h1>
<div class="counters">{counter_html}</div>
{ledger_table}
""".strip()
    return page(title="DARK FACTORY", factory=factory, body=body, cache=cache)


def render_task(factory: Factory, task_id: str, *, cache: "_SnapshotCache") -> str:
    project, task = _find_task(factory, task_id)
    verification = snapshot_mod.verification_for(project, task_id)

    gate_rows = [
        [
            esc(g.name) + ("" if g.required else ' <span class="unavail">(not required)</span>'),
            cell(g.status_claim if g.status_claim is not None else "unavailable (no status recorded)"),
            "FRESH" if g.fresh is True else "STALE" if g.fresh is False else "unavailable",
            f'<span class="plain">{esc(_GATE_PLAIN.get(g.name, "(no plain description)"))}</span>',
        ]
        for g in task.gates
    ]
    gates_table = table(["gate", "claim", "observed freshness", "in plain words"], gate_rows)

    events = [e for e in project.events if e.task_id == task_id][-25:]
    event_rows = [
        [cell(e.timestamp), esc(e.event_type), esc(e.provenance_kind.value), esc(e.source)]
        for e in reversed(events)
    ]
    events_table = table(["timestamp", "type", "kind", "source"], event_rows)

    color = {"FRESH": "#3fb950", "STALE": "#d29922", "BROKEN": "#f85149", "NONE": "#7d8590"}.get(
        verification.status, "#7d8590"
    )

    def _title_cell(s: Any) -> str:
        title = cell(s.title)
        if isinstance(s.summary_plain, str):
            return f'{title} <span class="plain">— {esc(s.summary_plain)}</span>'
        return title

    def _blocking_cell(s: Any) -> str:
        reason = cell(s.blocking_reason)
        if isinstance(s.blocking_reason_plain, str):
            return f'{esc(s.blocking_reason_plain)} <span class="small">({reason})</span>'
        return reason

    def _sub_stalled_cell(s: Any) -> str:
        if not s.stalled:
            return "-"
        suffix = f" ({esc(fmt(s.stalled_for))})" if isinstance(s.stalled_for, str) else ""
        return badge("STALLED") + suffix

    subtask_rows = [
        [
            esc(s.subtask_id),
            _title_cell(s),
            f"{cell(s.agent)} / {cell(s.model)}",
            cell(s.status_claim),
            str(len(s.commits)),
            cell(s.last_commit_at),
            fmt(s.within_owned_paths) if not isinstance(s.within_owned_paths, bool) else (
                "yes" if s.within_owned_paths else f"no ({', '.join(s.offending_paths)})"
            ),
            _blocking_cell(s),
            _sub_stalled_cell(s),
        ]
        for s in task.subtasks
    ]
    subtasks_table = table(
        ["id", "title", "agent/model", "claim status", "commits", "last commit",
         "within owned paths", "blocking reason", "stalled"],
        subtask_rows,
    )

    body = f"""
<h1>{esc(task.task_id)} — {esc(fmt(task.title))}</h1>
<div class="box">
  <div>claim {cell(task.status_claim)} — derived {badge(task.status_derived)}</div>
  <div>{esc(task.derived_reason)}</div>
  <div>worktree: {cell(task.source_worktree)} — branch: {cell(task.branch)}</div>
</div>

<h2>Verification</h2>
<div class="box">
  <div>status: <span class="badge" style="color:{color}">{esc(verification.status)}</span></div>
  <div>current HEAD: {cell(verification.current_head)}</div>
  <div>verified sha: {cell(verification.verified_sha)}</div>
  <div>reason: {esc(verification.reason)}</div>
  <div class="plain">in plain words: {esc(_plain_for_task(task))}</div>
</div>

<h2>Gates (claim / observed)</h2>
{gates_table}

<h2>Subtasks</h2>
{subtasks_table}

<h2>Recent events</h2>
{events_table}
""".strip()
    return page(title=f"{task.task_id} — DARK FACTORY", factory=factory, body=body, cache=cache)


# --- app --------------------------------------------------------------


class _SnapshotCache:
    """Build once at start (~18s over this repo), cache in memory. `refresh()`
    forces a rebuild — wired to `?refresh=1` on every route.

    A background daemon thread also polls every `watch_interval` seconds
    (`watch_interval <= 0` disables it): the key is (git HEAD sha of
    `factory_root`, the max mtime of any file under `.harness/`, skipping
    `.harness/evidence`, plus — for every `worktrees:` entry listed under any
    project in `.harness/factory.yaml` (see `ledger.ProjectConfig.worktrees`)
    that exists on disk — that worktree's own HEAD sha and its own
    `.harness/` max mtime, same evidence-skip rule; a worktree missing on
    disk is skipped silently). When the key changes since the last build,
    the snapshot is rebuilt and swapped in under `_lock`. `check_for_changes()`
    is that same check exposed as a plain method — tests call it directly
    rather than depending on the thread's timing — and is guarded against
    concurrent rebuilds by `_rebuild_lock` (a non-blocking acquire, so a
    check that arrives mid-rebuild is simply skipped rather than queued).
    """

    def __init__(
        self,
        *,
        factory_root: Path,
        watch_interval: float = 10.0,
        stall_minutes: float = stall.DEFAULT_STALL_MINUTES,
    ) -> None:
        self.factory_root = factory_root
        self.config = ledger.load_factory_config(factory_root)
        self.watch_interval = watch_interval
        self.stall_minutes = stall_minutes
        self._lock = threading.Lock()
        self._rebuild_lock = threading.Lock()
        self._factory: Factory | None = None
        self._key: tuple[str | None, float, tuple[tuple[str | None, float], ...]] | None = None
        self._rebuilding = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def rebuilding(self) -> bool:
        return self._rebuilding

    def current_head_sha(self) -> str | None:
        return gitview.current_head(self.factory_root)

    def get(self, *, refresh: bool = False) -> Factory:
        with self._lock:
            factory = self._factory
        if factory is not None and not refresh:
            return factory
        self._rebuild_now()
        with self._lock:
            assert self._factory is not None
            return self._factory

    def _compute_key(self) -> tuple[str | None, float, tuple[tuple[str | None, float], ...]]:
        worktree_keys: list[tuple[str | None, float]] = []
        for project in self.config.projects:
            for wt in project.worktrees:
                if not wt.path.exists():
                    continue
                worktree_keys.append(
                    (gitview.current_head(wt.path), self._harness_max_mtime(wt.path / ".harness"))
                )
        return (
            self.current_head_sha(),
            self._harness_max_mtime(self.factory_root / ".harness"),
            tuple(worktree_keys),
        )

    def _harness_max_mtime(self, root: Path) -> float:
        if not root.exists():
            return 0.0
        max_mtime = 0.0
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                if current == root and entry.name == "evidence":
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    max_mtime = max(max_mtime, entry.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
        return max_mtime

    def _rebuild_now(self) -> None:
        """Unconditional rebuild: startup and `?refresh=1` both go through
        here. The watcher goes through `check_for_changes()` instead, which
        skips the rebuild when the key has not moved."""
        factory = snapshot_mod.build_snapshot(
            repo_root=self.factory_root, factory_config=self.config, stall_minutes=self.stall_minutes
        )
        key = self._compute_key()
        with self._lock:
            self._factory = factory
            self._key = key
        print(f"controlplane: snapshot rebuilt (HEAD {key[0]})", flush=True)

    def check_for_changes(self) -> bool:
        """The watcher's periodic check. Returns True iff it rebuilt."""
        if not self._rebuild_lock.acquire(blocking=False):
            return False
        try:
            new_key = self._compute_key()
            with self._lock:
                current_key = self._key
            if current_key is not None and new_key == current_key:
                return False
            self._rebuilding = True
            try:
                factory = snapshot_mod.build_snapshot(
                    repo_root=self.factory_root,
                    factory_config=self.config,
                    stall_minutes=self.stall_minutes,
                )
                with self._lock:
                    self._factory = factory
                    self._key = new_key
                print(f"controlplane: snapshot rebuilt (HEAD {new_key[0]})", flush=True)
                return True
            finally:
                self._rebuilding = False
        finally:
            self._rebuild_lock.release()

    def start_watch(self) -> None:
        if self.watch_interval <= 0:
            return

        def _loop() -> None:
            while not self._stop.wait(self.watch_interval):
                try:
                    self.check_for_changes()
                except Exception as exc:  # pragma: no cover - defensive
                    print(f"controlplane: watch check failed: {exc}", flush=True)

        self._thread = threading.Thread(target=_loop, daemon=True, name="controlplane-watch")
        self._thread.start()


def create_app(
    factory_root: Path,
    verify: bool = False,
    watch_interval: float = 10.0,
    stall_minutes: float = stall.DEFAULT_STALL_MINUTES,
) -> FastAPI:
    """`verify` is accepted for CLI-flag compatibility but ignored — the MVP
    skips the slow verification engine entirely (fast path only).
    `watch_interval` (seconds) controls the background auto-refresh
    watcher; 0 disables it (see `_SnapshotCache`). `stall_minutes` is the
    no-activity threshold the stall detector flags a `running`/
    `in-progress`/`gated` record against."""
    factory_root = Path(factory_root).resolve()
    cache = _SnapshotCache(
        factory_root=factory_root, watch_interval=watch_interval, stall_minutes=stall_minutes
    )
    # Build once at start rather than lazily on first request.
    cache.get()
    cache.start_watch()

    app = FastAPI(title="Dark Factory Control Plane (MVP)")
    app.state.snapshot_cache = cache

    def _refresh(request: Request) -> bool:
        return request.query_params.get("refresh") == "1"

    @app.get("/", response_class=HTMLResponse)
    def html_index(request: Request) -> HTMLResponse:
        factory = cache.get(refresh=_refresh(request))
        return HTMLResponse(render_index(factory, cache=cache))

    @app.get("/t/{task_id}", response_class=HTMLResponse)
    def html_task(task_id: str, request: Request) -> HTMLResponse:
        factory = cache.get(refresh=_refresh(request))
        return HTMLResponse(render_task(factory, task_id, cache=cache))

    @app.get("/api/snapshot")
    def api_snapshot(request: Request) -> JSONResponse:
        factory = cache.get(refresh=_refresh(request))
        return JSONResponse(_encode(factory))

    return app
