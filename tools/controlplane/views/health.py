"""`/health` — design.md §26: metrics computable from ledger + git only; cost
tracking is explicitly `unavailable`."""

from __future__ import annotations

from tools.controlplane.model import Factory
from tools.controlplane.views.common import cell, esc, page, table


def render(factory: Factory) -> str:
    sections = []
    for p in factory.projects:
        h = p.health
        if h is None:
            sections.append(f"<h2>{esc(p.project_id)}</h2><p class=\"unavail\">unavailable — health metrics were not built for this project</p>")
            continue
        regate_rows = [[esc(tid), cell(count)] for tid, count in h.regate_counts.items()]
        sections.append(
            f"""
<h2>{esc(p.project_id)}</h2>
<div class="box">
  <div>tasks total: {h.tasks_total} — stale: {h.tasks_stale} — needs human: {h.tasks_needs_human}</div>
  <div>{esc(h.stale_rate_text)}</div>
  <div>human intervention count: {h.human_intervention_count}</div>
  <div>cost: {cell(h.cost)}</div>
</div>
<h3>Re-gate counts</h3>
{table(["task", "re-gate commits"], regate_rows)}
""".strip()
        )

    body = f"""
<h1>Health</h1>
{''.join(sections)}
""".strip()
    return page(title="health — DARK FACTORY", factory=factory, body=body)
