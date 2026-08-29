"""Shared HTML plumbing for every view (design.md §7, §9).

No templating engine — `string.Template`/f-strings plus `html.escape`
(design.md §1). Every helper here is pure string assembly; nothing reads the
filesystem or git. `esc()` is the only path text reaches HTML through, and
`fmt()` is the only path a `model.py` value (including `Unavailable`) reaches
text through, so a fabricated value has nowhere to sneak in: an `Unavailable`
always renders as `unavailable (<reason>)`.
"""

from __future__ import annotations

import html
from typing import Any, Iterable, Sequence

from tools.controlplane.model import (
    Factory,
    Provenance,
    TaskState,
    Unavailable,
)

TITLE = "DARK FACTORY"

# design.md: green/amber/red status colors on a dark terminal ground.
_STATE_COLOR = {
    TaskState.PLANNED: "#7d8590",
    TaskState.READY: "#7d8590",
    TaskState.RUNNING: "#58a6ff",
    TaskState.WAITING: "#d29922",
    TaskState.BLOCKED: "#f85149",
    TaskState.VERIFYING: "#58a6ff",
    TaskState.AUDITING: "#58a6ff",
    TaskState.VERIFIED: "#3fb950",
    TaskState.FAILED: "#f85149",
    TaskState.STALE: "#d29922",
    TaskState.NEEDS_HUMAN: "#f85149",
    TaskState.SHIPPED: "#3fb950",
    TaskState.ABANDONED: "#7d8590",
}

CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  background: #0b0e12;
  color: #c9d1d9;
  font-family: "SF Mono", "JetBrains Mono", "Fira Code", Menlo, Consolas, "Courier New", monospace;
  font-size: 13px;
  line-height: 1.5;
  margin: 0;
  padding: 0 0 3rem 0;
}
a { color: #58a6ff; text-decoration: none; }
a:hover { text-decoration: underline; }
.wrap { max-width: 1180px; margin: 0 auto; padding: 1.25rem 1.5rem; }
header.df-header {
  border-bottom: 1px solid #30363d;
  padding: 1rem 1.5rem;
  background: #0d1117;
}
header.df-header .title { font-size: 1.1rem; font-weight: 700; letter-spacing: 0.08em; color: #e6edf3; }
header.df-header .stamp { color: #7d8590; margin-top: 0.15rem; }
header.df-header .verifier { margin-top: 0.35rem; }
nav.df-nav { display: flex; flex-wrap: wrap; gap: 0.15rem 1rem; padding: 0.6rem 1.5rem; border-bottom: 1px solid #21262d; background: #0d1117; }
nav.df-nav a { color: #8b949e; }
nav.df-nav a:hover { color: #58a6ff; }
h1 { font-size: 1.05rem; color: #e6edf3; margin: 1.4rem 0 0.6rem 0; border-bottom: 1px solid #21262d; padding-bottom: 0.35rem; }
h2 { font-size: 0.95rem; color: #e6edf3; margin: 1.2rem 0 0.5rem 0; }
h3 { font-size: 0.85rem; color: #adbac7; margin: 1rem 0 0.4rem 0; }
table { border-collapse: collapse; width: 100%; margin: 0.4rem 0 1.1rem 0; }
th, td { border: 1px solid #21262d; padding: 0.35rem 0.55rem; text-align: left; vertical-align: top; }
th { background: #0d1117; color: #8b949e; font-weight: 600; text-transform: uppercase; font-size: 0.72rem; letter-spacing: 0.03em; }
td.num { text-align: right; }
tr:hover td { background: #10151c; }
.rule { border: none; border-top: 1px solid #21262d; margin: 1.1rem 0; }
.badge { display: inline-block; padding: 0.05rem 0.45rem; border-radius: 3px; font-size: 0.72rem; font-weight: 700; border: 1px solid currentColor; }
.counters { display: flex; flex-wrap: wrap; gap: 0.6rem; margin: 0.8rem 0 1.2rem 0; }
.counter { border: 1px solid #21262d; padding: 0.5rem 0.85rem; min-width: 7rem; background: #0d1117; }
.counter .n { font-size: 1.3rem; font-weight: 700; color: #e6edf3; }
.counter .k { color: #8b949e; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.03em; }
.triple { display: flex; gap: 1.1rem; flex-wrap: wrap; margin: 0.4rem 0 0.9rem 0; }
.triple .col { border: 1px solid #21262d; padding: 0.5rem 0.7rem; min-width: 12rem; flex: 1; }
.triple .col .k { color: #8b949e; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.03em; margin-bottom: 0.2rem; }
.unavail { color: #d29922; font-style: italic; }
.mono { font-family: inherit; }
.pill { color: #7d8590; }
footer.df-footer { border-top: 1px solid #21262d; margin-top: 2rem; padding: 1rem 1.5rem; color: #8b949e; }
footer.df-footer ul { margin: 0.3rem 0 0 0; padding-left: 1.1rem; }
footer.df-footer li { margin: 0.15rem 0; }
.mode-badge { border: 1px solid #d29922; color: #d29922; padding: 0 0.4rem; border-radius: 3px; font-size: 0.7rem; }
.filters { color: #8b949e; margin-bottom: 0.6rem; }
.box { border: 1px solid #21262d; padding: 0.6rem 0.85rem; margin: 0.5rem 0 1rem 0; background: #0d1117; }
""".strip()


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def fmt(value: Any) -> str:
    """The single path any model value becomes text through.

    An `Unavailable` (or a decoded `{"unavailable": "..."}` mapping, which is
    what a value looks like after a JSON round-trip) always renders with its
    reason attached — never blank, never a bare dash pretending to be data.
    """
    if isinstance(value, Unavailable):
        return f"unavailable ({value.reason})"
    if isinstance(value, dict) and set(value.keys()) == {"unavailable"}:
        return f"unavailable ({value['unavailable']})"
    if isinstance(value, Provenance):
        return value.value
    if isinstance(value, TaskState):
        return value.value
    if value is None:
        return "unavailable (no value recorded)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return ", ".join(fmt(v) for v in value) if value else "(none)"
    return str(value)


def cell(value: Any) -> str:
    """`fmt()` a value and escape it for a table cell, marking unavailables."""
    text = fmt(value)
    if text.startswith("unavailable"):
        return f'<span class="unavail">{esc(text)}</span>'
    return esc(text)


def state_badge(state: Any) -> str:
    if isinstance(state, TaskState):
        color = _STATE_COLOR.get(state, "#7d8590")
        return f'<span class="badge" style="color:{color}">{esc(state.value)}</span>'
    text = fmt(state)
    color = "#f85149" if text.startswith("unavailable") else "#7d8590"
    return f'<span class="badge" style="color:{color}">{esc(text)}</span>'


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], *, empty: str = "(none)") -> str:
    """`rows` are already-HTML cell strings (built via `cell()`/`esc()`
    upstream) — this function only assembles the grid."""
    rows = list(rows)
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    if not rows:
        colspan = max(len(headers), 1)
        body = f'<tr><td colspan="{colspan}" class="unavail">{esc(empty)}</td></tr>'
    else:
        body = "".join(
            "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows
        )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def triple(claim: Any, observed: Any, verified: Any) -> str:
    """design.md §0: claim / observed / verified, always as three labelled
    columns wherever a state is displayed."""
    cols = [("claim", claim), ("observed", observed), ("verified", verified)]
    parts = []
    for label, value in cols:
        parts.append(
            f'<div class="col"><div class="k">{esc(label)}</div><div>{cell(value)}</div></div>'
        )
    return f'<div class="triple">{"".join(parts)}</div>'


def nav() -> str:
    links = [
        ("/", "factory"),
        ("/attention", "attention"),
        ("/agents", "agents"),
        ("/events", "events"),
        ("/invariants", "invariants"),
        ("/limitations", "limitations"),
        ("/health", "health"),
        ("/memory", "memory"),
    ]
    return '<nav class="df-nav">' + "".join(
        f'<a href="{esc(href)}">{esc(label)}</a>' for href, label in links
    ) + "</nav>"


def verifier_line(factory: Factory) -> str:
    v = factory.verification
    if v.available:
        return (
            f"verification engine: as of {esc(fmt(v.head_sha))} {esc(fmt(v.ran_at))} — "
            f"{v.blocking} blocking, {v.warnings} warning(s)"
        )
    return f"verification engine: {esc(v.reason)}"


def header(factory: Factory, *, subtitle: str = "") -> str:
    stamp = fmt(factory.as_of)
    sub = f'<div class="stamp">{esc(subtitle)}</div>' if subtitle else ""
    mode = (
        f'<span class="mode-badge">{esc(factory.mode)}</span>'
        if factory.mode != "live"
        else ""
    )
    return f"""
<header class="df-header">
  <div class="title">{esc(TITLE)} {mode}</div>
  <div class="stamp">as of {esc(stamp)}</div>
  <div class="verifier">{verifier_line(factory)}</div>
  {sub}
</header>
""".strip()


def footer(limitations: Sequence[Any]) -> str:
    items = "".join(f"<li>{esc(fmt(getattr(lim, 'title', lim)))}</li>" for lim in limitations)
    return f"""
<footer class="df-footer">
  <div>Known limitations of this control plane (design.md §9, §23) — never hidden:</div>
  <ul>{items}</ul>
</footer>
""".strip()


def page(*, title: str, factory: Factory, body: str, subtitle: str = "") -> str:
    limitations = list(factory.limitations)
    return f"""<title>{esc(title)}</title>
<style>{CSS}</style>
{header(factory, subtitle=subtitle)}
{nav()}
<div class="wrap">
{body}
</div>
{footer(limitations)}
"""
