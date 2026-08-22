"""PlatformRuntime port (was IPlatformRuntime.ts). ADR 0034-0036."""
from __future__ import annotations

from typing import Protocol


class PlatformRuntime(Protocol):
    def get_health(self) -> str: ...

    def snapshot(self) -> str:
        """Returns a snapshot id."""
        ...

    def restore(self, snapshot_id: str) -> None: ...
