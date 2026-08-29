"""`/p/{pid}/t/{tid}` — design.md §7, §11: task detail, the VERIFICATION
panel, gates table with claim/observed/verified columns, failure
classification, risk summary, analysis attestation."""

from __future__ import annotations

from tools.controlplane.model import Factory, Project, Task, Verification
from tools.controlplane.views.common import cell, esc, fmt, page, state_badge, table, triple


def render(factory: Factory, project: Project, task: Task, verification: Verification) -> str:
    gate_rows = []
    for g in task.gates:
        gate_rows.append(
            [
                esc(g.name) + ("" if g.required else ' <span class="pill">(not required)</span>'),
                cell(g.status_claim if g.status_claim is not None else "unavailable — no status recorded"),
                "yes" if g.provenance_complete else esc("no: " + ", ".join(g.missing_fields)),
                (
                    "FRESH"
                    if g.fresh is True
                    else "STALE" if g.fresh is False else "unavailable"
                ),
                cell(g.ran_at),
                cell(g.reviewer),
                cell(g.implementer),
                cell(g.head_sha),
            ]
        )
    gates_table = table(
        ["gate", "claim", "provenance complete", "observed freshness", "ran at", "reviewer", "implementer", "head sha"],
        gate_rows,
    )

    failure_html = ""
    if task.failure is not None:
        f = task.failure
        failure_html = f"""
<h2>Failure classification (design.md §4)</h2>
<div class="box">
  <div>class: <strong>{esc(f.failure_class.value)}</strong> — confidence {esc(f.confidence.value)}</div>
  <div>{esc(f.note)}</div>
  <div>test executed: {esc(fmt(f.test_executed))}</div>
  <div>artifact available: {esc(fmt(f.artifact_available))}</div>
</div>
""".strip()

    verify_panel = f"""
<h2>Verification (design.md §11)</h2>
<div class="box">
  <div>status: {state_html(verification.status)}</div>
  <div>current HEAD: {cell(verification.current_head)}</div>
  <div>verified sha: {cell(verification.verified_sha)}</div>
  <div>reason: {esc(verification.reason)}</div>
  <div>affected evidence: {cell(verification.affected_evidence)}</div>
  <div>unaffected evidence: {cell(verification.unaffected_evidence)}</div>
</div>
""".strip()

    triple_block = triple(task.status_claim, task.derived_reason, verification.status)

    risk = task.risk
    risk_html = (
        f"""
<div class="box">
  <div>surfaces: {risk.surfaces}</div>
  <div>production impacting: {esc(fmt(risk.production_impacting))}</div>
  <div>blocking claims: {risk.blocking_claims} — accepted-risk: {risk.accepted_risk_claims} — deferred: {risk.deferred_claims} — verified: {risk.verified_claims}</div>
</div>
""".strip()
        if risk.present
        else '<p class="unavail">unavailable — no .risk.yaml recorded for this task</p>'
    )

    analysis = task.analysis
    analysis_html = (
        f"""
<div class="box">
  <div>tier: {cell(analysis.tier)} — kind: {cell(analysis.kind)}</div>
  <div>attested: {esc(fmt(analysis.attested))}</div>
  <div>reviewer: {cell(analysis.attestation_reviewer)} — head sha: {cell(analysis.attestation_head_sha)}</div>
</div>
""".strip()
        if analysis.present
        else '<p class="unavail">unavailable — no .analysis.yaml recorded for this task</p>'
    )

    body = f"""
<h1>{esc(task.task_id)} — {esc(fmt(task.title))}</h1>
<p>{cell(task.objective)}</p>

<div class="box">
  <div>phase {cell(task.phase)} — assigned {cell(task.assigned_agent)}</div>
  <div>claim {cell(task.status_claim)} — derived {state_badge(task.status_derived)}</div>
  <div>{esc(task.derived_reason)}</div>
  <div>created {cell(task.created_at)} — started {cell(task.started_at)} — completed {cell(task.completed_at)} — last activity {cell(task.last_activity)}</div>
  <div>current commit {cell(task.current_commit)} — verified commit {cell(task.verified_commit)}</div>
  <div>re-gate commits observed: {cell(task.regate_count)}</div>
  <div>reconciliation present: {esc(fmt(task.reconciliation_present))}</div>
</div>

<h2>Claim / observed / verified</h2>
{triple_block}

{verify_panel}

<h2>Gates</h2>
{gates_table}

{failure_html}

<h2>Risk</h2>
{risk_html}

<h2>Analysis attestation</h2>
{analysis_html}
""".strip()

    return page(
        title=f"{task.task_id} — {project.project_id} — DARK FACTORY",
        factory=factory,
        body=body,
    )


def state_html(status: str) -> str:
    color = {"FRESH": "#3fb950", "STALE": "#d29922", "BROKEN": "#f85149", "NONE": "#7d8590"}.get(
        status, "#7d8590"
    )
    return f'<span class="badge" style="color:{color}">{esc(status)}</span>'
