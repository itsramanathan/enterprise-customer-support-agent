"""ToolRegistry, ToolExecutor ports (was IToolRegistry.ts). ADR 0014-0015."""
from __future__ import annotations

from typing import Protocol

from enterprise_support_agent.domain.plans import ToolResult


class ToolRegistry(Protocol):
    def lookup_tool(self, tool_name: str) -> str:
        """Returns the signed registry snapshot id backing this tool."""
        ...


class ToolExecutor(Protocol):
    def prepare(self, tool_name: str, session_id: str) -> str:
        """Returns a prepared idempotency key (2PC phase 1)."""
        ...

    def confirm(self, prepared_key: str) -> ToolResult:
        """Commits the prepared call (2PC phase 2)."""
        ...

    def validate_side_effect(self, tool_result: ToolResult) -> bool:
        """Post-execution verification; unknown verification returns False."""
        ...
