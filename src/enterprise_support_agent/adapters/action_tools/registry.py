"""Registry: signed/versioned tool lookup (ADR 0014). Stub — registration is
never sufficient for authorization; that is Governance's job, not this one's."""
from __future__ import annotations

from enterprise_support_agent.trace import emit


class StubToolRegistry:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def lookup_tool(self, tool_name: str) -> str:
        emit(
            "action_tools",
            "lookup_tool",
            "platform",
            f"stub: returned snapshot_id for {tool_name}",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return "registry-snapshot-1"
