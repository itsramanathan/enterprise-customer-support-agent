"""IdentityProvider port (spec §2). `authenticate` returns a `UserRecord`
on success or `None` — never raises for "wrong credentials", only for
infrastructure failure."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class UserRecord:
    id: uuid.UUID
    email: str


class IdentityProvider(Protocol):
    def authenticate(self, *, email: str, secret: str | None) -> UserRecord | None: ...
