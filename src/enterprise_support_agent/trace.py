"""Trace-event emission shared by every stub adapter (BLUEPRINT.md §6).

Writes each event to the console (human-readable) and to a JSONL log file
(one JSON object per line, appended) so a run can be parsed and diffed
later. The log path is read fresh on every call from
ENTERPRISE_SUPPORT_AGENT_TRACE_LOG (default: logs/trace.log under the
current working directory), so tests can point it at a temp file without
polluting the demo's own log.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

_DEFAULT_LOG_PATH = os.path.join(os.getcwd(), "logs", "trace.log")


def log_path() -> str:
    return os.environ.get("ENTERPRISE_SUPPORT_AGENT_TRACE_LOG", _DEFAULT_LOG_PATH)


@dataclass(frozen=True)
class TraceEvent:
    timestamp: str
    trace_id: str
    session_id: str
    component: str
    action: str
    handoff_to: str | None
    detail: str


def emit(
    component: str,
    action: str,
    handoff_to: str | None,
    detail: str,
    *,
    session_id: str,
    trace_id: str,
) -> TraceEvent:
    event = TraceEvent(
        timestamp=datetime.now(timezone.utc).isoformat(),
        trace_id=trace_id,
        session_id=session_id,
        component=component,
        action=action,
        handoff_to=handoff_to,
        detail=detail,
    )
    print(
        f"{event.timestamp}  {event.trace_id[:8]}  {component:<14} "
        f"{action:<28} -> {(handoff_to or '-'):<14} {detail}"
    )
    path = log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(event)) + "\n")
    return event
