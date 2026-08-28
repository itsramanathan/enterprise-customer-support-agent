"""`BlobStore` port (TASK-0011, `docs/specs/phase2-contracts.md` §12.2,
ADR 0039 decision 3: "Bytes are streamed through a port with no
whole-object API"). Every method either writes one chunk at a time
(`BlobWriter.write`) or yields chunks (`open_read`) — there is NO method
that returns the whole object as `bytes`, and none may be added; the
upload/download routes (group c) and the reconciler
(`adapters/knowledge/blob_reconciler.py`) are the only callers, and none
of them may spool a whole object into memory.

`open_write`/`open_read` are declared as plain `def`s returning an
`AsyncContextManager`/`AsyncIterator` respectively — the caller drives
them with `async with store.open_write(key) as writer:` and
`async for chunk in store.open_read(key):`; neither call itself needs to
be awaited.

The local disk adapter (`adapters/knowledge/blob_store_local.py`) is the
only implementation in this phase; an S3-compatible adapter behind this
same port is a Phase 7 configuration change (ADR 0039 decision 3's own
closing sentence).

Keys are opaque and UUID-derived — `new_key()`/`temp_key_for()` below are
the ONE place a key is minted, so no caller ever builds one out of user
text (contracts §12.2: "keys are `<uuid[:2]>/<uuid>` ... never user
text")."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import AsyncContextManager, AsyncIterator, Protocol

__all__ = ["BlobStat", "BlobStore", "BlobWriter", "new_key", "temp_key_for"]


class BlobWriter(Protocol):
    """Yielded by `BlobStore.open_write` inside its `async with` block.
    `write` is called once per chunk, in order; there is no `close()` on
    this Protocol — the store's `open_write` context manager owns commit/
    abort semantics (finalizing the object on a clean exit, removing the
    partial object on an exception)."""

    async def write(self, chunk: bytes) -> None: ...


@dataclass(frozen=True)
class BlobStat:
    """`BlobStore.stat`'s non-`None` result — just the size an object
    occupies on the store. Nothing else (no mtime, no content-type):
    those live in the `knowledge_blobs` ledger row (§12.1), never
    reconstructed from the filesystem."""

    size: int


class BlobStore(Protocol):
    """§12.2, exactly. No method here returns `bytes` and none may be
    added — that discipline is pinned by a static invariant
    (`tests/invariants` per contracts §12.9: "no `-> bytes` on the
    port")."""

    def open_write(self, key: str) -> AsyncContextManager[BlobWriter]:
        """Opens `key` for streamed writing. On a clean exit from the
        `async with` block, the written bytes are committed under `key`.
        On an exception propagating out of the block, the adapter removes
        the partial object at `key` before re-raising — callers never see
        a half-written object left behind by their own failure."""
        ...

    def open_read(self, key: str) -> AsyncIterator[bytes]:
        """Streams `key`'s bytes as an async sequence of chunks, in
        order. Raises if `key` does not exist — callers that need
        existence-without-reading use `stat` first (the download route
        and the reconciler both do)."""
        ...

    async def rename(self, src: str, dst: str) -> None:
        """Atomic within one filesystem (the local adapter's `os.rename`,
        contracts §12.2/ADR 0039 decision 1: "finalizes with an atomic
        rename from a temporary key"). Refuses if `dst`'s resolved parent
        would escape the store's root."""
        ...

    async def delete(self, key: str) -> None:
        """Idempotent: deleting a `key` that does not exist returns
        normally rather than raising (contracts §12.2: "`delete` of a
        missing key returns normally") — the reconciler relies on this to
        stay idempotent across re-runs."""
        ...

    async def stat(self, key: str) -> BlobStat | None:
        """The object's size, or `None` if `key` does not exist. Used by
        the reconciler (§12.4 stage 2) to decide whether a `finalized`
        row's object is missing."""
        ...


def new_key() -> str:
    """Mints a fresh, opaque storage key: `<uuid[:2]>/<uuid>` (contracts
    §12.2). Never derived from anything a caller supplies — a filename, a
    title, a source id — so a key can never leak user text into a path."""
    value = uuid.uuid4().hex
    return f"{value[:2]}/{value}"


def temp_key_for(key: str) -> str:
    """The temporary key a final key is staged under before `rename`
    commits it (contracts §12.2/§12.3 step 3). A `.tmp` suffix on the
    same opaque key — still never user text."""
    return f"{key}.tmp"
