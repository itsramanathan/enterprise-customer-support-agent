"""`/runs/{tid}` — design.md §19: one synthetic run per task, timeline +
duration."""

from __future__ import annotations

from tools.controlplane.model import Factory, Run
from tools.controlplane.model import Event
from tools.controlplane.views.common import cell, esc, page, table


def render(factory: Factory, task_id: str, run: Run | None, events: list[Event]) -> str:
    if run is None:
        body = f'<h1>Run: {esc(task_id)}</h1><p class="unavail">unavailable — no synthetic run could be built for this task (no events)</p>'
        return page(title=f"run {task_id} — DARK FACTORY", factory=factory, body=body)

    event_rows = [
        [cell(e.timestamp), esc(e.event_type), esc(e.provenance_kind.value), esc(e.source)]
        for e in events
        if e.event_id in run.event_ids
    ]

    body = f"""
<h1>Run: {esc(task_id)}</h1>
<div class="box">
  <div>started {cell(run.started_at)} — ended {cell(run.ended_at)}</div>
  <div>duration (seconds): {cell(run.duration_seconds)}</div>
  <div>this run id is synthetic (one per task in v1) — see /limitations</div>
</div>
<h2>Timeline</h2>
{table(["timestamp", "type", "kind", "source"], event_rows)}
""".strip()
    return page(title=f"run {task_id} — DARK FACTORY", factory=factory, body=body)
