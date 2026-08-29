"""`/events?project=&task=&agent=&type=&since=` — design.md §18: filtered
event stream."""

from __future__ import annotations

from typing import Sequence

from tools.controlplane.model import Event, Factory
from tools.controlplane.views.common import cell, esc, page, table


def matches(event: Event, *, project: str | None, task: str | None, agent: str | None,
            type_: str | None, since: str | None) -> bool:
    if project and event.project_id != project:
        return False
    if task and event.task_id != task:
        return False
    if agent and event.agent_id != agent:
        return False
    if type_ and event.event_type != type_:
        return False
    if since and isinstance(event.timestamp, str) and event.timestamp < since:
        return False
    return True


def filter_events(
    factory: Factory,
    *,
    project: str | None = None,
    task: str | None = None,
    agent: str | None = None,
    type_: str | None = None,
    since: str | None = None,
) -> list[Event]:
    out: list[Event] = []
    for p in factory.projects:
        for e in p.events:
            if matches(e, project=project, task=task, agent=agent, type_=type_, since=since):
                out.append(e)
    return out


def render(factory: Factory, events: Sequence[Event], *, filters: dict[str, str | None]) -> str:
    rows = [
        [
            cell(e.timestamp),
            esc(e.project_id),
            cell(e.task_id),
            cell(e.agent_id),
            esc(e.event_type),
            esc(e.provenance_kind.value),
            esc(e.source),
        ]
        for e in events
    ]
    active = ", ".join(f"{k}={v}" for k, v in filters.items() if v) or "(none)"
    body = f"""
<h1>Events ({len(events)})</h1>
<div class="filters">filters: {esc(active)}</div>
{table(["timestamp", "project", "task", "agent", "type", "kind", "source"], rows)}
""".strip()
    return page(title="events — DARK FACTORY", factory=factory, body=body)
