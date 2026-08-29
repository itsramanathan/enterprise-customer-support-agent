"""`/attention` — design.md §13: the attention queue, five questions each."""

from __future__ import annotations

from tools.controlplane.model import Factory
from tools.controlplane.views.common import cell, esc, page


def render(factory: Factory) -> str:
    items = [item for p in factory.projects for item in p.attention]

    if not items:
        body = '<h1>Attention</h1><p class="unavail">nothing needs a human decision right now (BLOCKED / FAILED / NEEDS_HUMAN / STALE queue is empty)</p>'
        return page(title="attention — DARK FACTORY", factory=factory, body=body)

    cards = []
    for item in items:
        task_id = fmt_task(item)
        heading = (
            f'<a href="/p/{esc(item.project_id)}/t/{esc(task_id)}">{esc(task_id)}</a>'
            if isinstance(item.task_id, str)
            else cell(item.task_id)
        )
        cards.append(
            f"""
<div class="box">
  <h3>{heading} — {esc(item.severity)}</h3>
  <div><strong>what happened:</strong> {esc(item.what_happened)}</div>
  <div><strong>why the factory cannot resolve it:</strong> {esc(item.why_unresolvable)}</div>
  <div><strong>what was tried:</strong> {cell(item.what_was_tried)}</div>
  <div><strong>decision required:</strong> {esc(item.decision_required)}</div>
  <div><strong>if nothing is done:</strong> {esc(item.if_nothing_is_done)}</div>
</div>
""".strip()
        )

    body = f"""
<h1>Attention queue ({len(items)})</h1>
{''.join(cards)}
""".strip()

    return page(title="attention — DARK FACTORY", factory=factory, body=body)


def fmt_task(item: object) -> str:
    task_id = getattr(item, "task_id", None)
    if isinstance(task_id, str):
        return task_id
    return str(task_id)
