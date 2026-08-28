"""Local-disk `BlobStore` adapter (TASK-0011, `docs/specs/
phase2-contracts.md` §12.2/§12.8, ADR 0039 decision 3). Root from
`Settings.knowledge_blob_root`, created `0700` at construction; refused
at construction if the root is, or resolves through, a symlink. Every
open (`open_write`/`open_read`) uses `O_NOFOLLOW` and a realpath
containment check against the resolved root; `rename` is `os.rename`
(atomic within one filesystem); `delete` of a missing key returns
normally. `stat` returns just the size, never following a symlink at the
final key.

No `aiofiles` dependency: every syscall is a plain, synchronous `os.*`
call wrapped in `asyncio.to_thread` — this codebase has no other
async-file need to justify a third-party dependency for it.

`READ_CHUNK_BYTES` below is an IO buffer size, not a product limit
(product limits — `KNOWLEDGE_UPLOAD_MAX_BYTES`, quota — live in Settings,
§12.8, out of this module's fence); it is a plain module constant for the
same reason other pure-IO chunk sizes in this codebase are never routed
through config.
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from enterprise_support_agent.ports.blob_store import BlobStat

__all__ = ["LocalBlobStore", "READ_CHUNK_BYTES"]

READ_CHUNK_BYTES = 65536

_DIR_MODE = 0o700
_FILE_MODE = 0o600


def _unlink_if_exists(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


class _LocalBlobWriter:
    """`BlobWriter` yielded by `LocalBlobStore.open_write` — wraps a
    single open file descriptor; `write` appends one chunk at a time."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    async def write(self, chunk: bytes) -> None:
        await asyncio.to_thread(os.write, self._fd, chunk)


class LocalBlobStore:
    """The local disk `BlobStore` (contracts §12.2). Constructed once per
    process (`api/main.py`'s app-state construction, `ingestion_worker.
    _amain`'s worker-deps construction) from `Settings.knowledge_blob_root`
    — never per request."""

    def __init__(self, root: str) -> None:
        if os.path.islink(root):
            raise ValueError(
                f"KNOWLEDGE_BLOB_ROOT {root!r} is a symlink; refusing to use it as a blob store root"
            )
        abs_root = os.path.abspath(root)
        os.makedirs(abs_root, mode=_DIR_MODE, exist_ok=True)
        os.chmod(abs_root, _DIR_MODE)
        real_root = os.path.realpath(abs_root)
        if real_root != abs_root:
            raise ValueError(
                f"KNOWLEDGE_BLOB_ROOT {root!r} resolves through a symlink (realpath {real_root!r} != "
                f"{abs_root!r}); refusing to use it as a blob store root"
            )
        self._root = abs_root
        self._root_real = real_root

    def _full_path(self, key: str) -> str:
        """Joins `key` under the root and refuses any key whose resolved
        realpath escapes it — the containment check `O_NOFOLLOW` alone
        does not cover (a symlink in an INTERMEDIATE directory component,
        not just the final one)."""
        if not key or key.startswith("/") or key.startswith("\\") or ".." in key.replace("\\", "/").split("/"):
            raise ValueError(f"invalid blob key {key!r}")
        full = os.path.join(self._root, key)
        real = os.path.realpath(full)
        if real != self._root_real and not real.startswith(self._root_real + os.sep):
            raise ValueError(f"blob key {key!r} resolves outside KNOWLEDGE_BLOB_ROOT")
        return full

    def _ensure_parent_dir(self, full_path: str) -> None:
        parent = os.path.dirname(full_path)
        os.makedirs(parent, mode=_DIR_MODE, exist_ok=True)
        os.chmod(parent, _DIR_MODE)

    @asynccontextmanager
    async def open_write(self, key: str) -> AsyncIterator[_LocalBlobWriter]:
        full = self._full_path(key)

        def _open() -> int:
            self._ensure_parent_dir(full)
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
            return os.open(full, flags, _FILE_MODE)

        fd = await asyncio.to_thread(_open)
        writer = _LocalBlobWriter(fd)
        try:
            yield writer
        except BaseException:
            await asyncio.to_thread(os.close, fd)
            await asyncio.to_thread(_unlink_if_exists, full)
            raise
        else:
            await asyncio.to_thread(os.close, fd)

    async def open_read(self, key: str) -> AsyncIterator[bytes]:
        full = self._full_path(key)

        def _open() -> int:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
            return os.open(full, flags)

        fd = await asyncio.to_thread(_open)
        try:
            while True:
                chunk = await asyncio.to_thread(os.read, fd, READ_CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk
        finally:
            await asyncio.to_thread(os.close, fd)

    async def rename(self, src: str, dst: str) -> None:
        src_full = self._full_path(src)
        dst_full = self._full_path(dst)

        def _rename() -> None:
            self._ensure_parent_dir(dst_full)
            os.rename(src_full, dst_full)

        await asyncio.to_thread(_rename)

    async def delete(self, key: str) -> None:
        full = self._full_path(key)
        await asyncio.to_thread(_unlink_if_exists, full)

    async def stat(self, key: str) -> BlobStat | None:
        full = self._full_path(key)

        def _stat() -> BlobStat | None:
            try:
                st = os.stat(full, follow_symlinks=False)
            except FileNotFoundError:
                return None
            return BlobStat(size=st.st_size)

        return await asyncio.to_thread(_stat)
