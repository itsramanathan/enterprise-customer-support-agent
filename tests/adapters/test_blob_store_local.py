"""RED-first tests for `adapters/knowledge/blob_store_local.py`'s
`LocalBlobStore` (TASK-0011, `docs/specs/phase2-contracts.md` §12.2/§12.8,
ADR 0039 decision 3) — offline, against a real temporary filesystem
(`tmp_path`), never a fake. No Postgres/network dependency, so these are
plain unit tests, not `@pytest.mark.infra`.
"""
from __future__ import annotations

import asyncio
import os
import stat as stat_module
from pathlib import Path

import pytest

from enterprise_support_agent.adapters.knowledge.blob_store_local import LocalBlobStore
from enterprise_support_agent.ports.blob_store import new_key, temp_key_for


def _mode(path: Path | str) -> int:
    return stat_module.S_IMODE(os.stat(path).st_mode)


def test_root_is_created_0700_and_a_symlinked_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "blobs"
    store = LocalBlobStore(str(root))
    assert root.is_dir()
    assert _mode(root) == 0o700

    # A root that is itself a symlink is refused at construction.
    real_target = tmp_path / "real-target"
    real_target.mkdir(mode=0o700)
    symlinked_root = tmp_path / "symlinked-root"
    symlinked_root.symlink_to(real_target, target_is_directory=True)
    with pytest.raises(ValueError):
        LocalBlobStore(str(symlinked_root))

    # A root whose PARENT resolves through a symlink is also refused.
    parent_target = tmp_path / "parent-target"
    parent_target.mkdir(mode=0o700)
    parent_symlink = tmp_path / "parent-symlink"
    parent_symlink.symlink_to(parent_target, target_is_directory=True)
    with pytest.raises(ValueError):
        LocalBlobStore(str(parent_symlink / "blobs"))

    del store  # constructed successfully above; nothing further to assert on it


def test_open_refuses_symlinks_and_keys_whose_realpath_escapes_the_root(tmp_path: Path) -> None:
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        key = new_key()

        # Plant a symlink AT the key path (pointing outside the root) —
        # open_write must refuse it via O_NOFOLLOW, never follow it.
        outside_target = tmp_path / "outside.txt"
        outside_target.write_bytes(b"do not overwrite me")
        full_path = os.path.join(store._root, key)  # type: ignore[attr-defined]
        os.makedirs(os.path.dirname(full_path), mode=0o700, exist_ok=True)
        os.symlink(outside_target, full_path)

        # The realpath containment check (ValueError) or O_NOFOLLOW itself
        # (OSError) may be whichever one fires first — either is a refusal,
        # never a follow.
        with pytest.raises((OSError, ValueError)):
            async with store.open_write(key) as writer:
                await writer.write(b"hello")

        assert outside_target.read_bytes() == b"do not overwrite me"

        # A symlink INSIDE the root (so the realpath containment check
        # alone would pass) is still refused — this isolates O_NOFOLLOW
        # itself as the mechanism, not just containment.
        inside_target = tmp_path / "blobs" / "inside-target.txt"
        inside_target.write_bytes(b"also do not overwrite me")
        key2 = new_key()
        full_path2 = os.path.join(store._root, key2)  # type: ignore[attr-defined]
        os.makedirs(os.path.dirname(full_path2), mode=0o700, exist_ok=True)
        os.symlink(inside_target, full_path2)
        with pytest.raises(OSError):
            async with store.open_write(key2) as writer:
                await writer.write(b"hello")
        assert inside_target.read_bytes() == b"also do not overwrite me"

        # A key containing ".." is refused before any syscall is attempted.
        with pytest.raises(ValueError):
            async with store.open_write("../escape"):
                pass

    asyncio.run(_run())


def test_write_rename_read_round_trip_streams_identical_bytes_and_delete_of_missing_is_success(
    tmp_path: Path,
) -> None:
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        key = new_key()
        temp_key = temp_key_for(key)
        payload = b"x" * 200_000 + b"tail-bytes"

        async with store.open_write(temp_key) as writer:
            # Write in multiple chunks to exercise streaming, not a single
            # whole-object write.
            mid = len(payload) // 2
            await writer.write(payload[:mid])
            await writer.write(payload[mid:])

        await store.rename(temp_key, key)

        collected = bytearray()
        async for chunk in store.open_read(key):
            collected.extend(chunk)
        assert bytes(collected) == payload

        blob_stat = await store.stat(key)
        assert blob_stat is not None
        assert blob_stat.size == len(payload)

        assert _mode(os.path.join(store._root, key)) == 0o600  # type: ignore[attr-defined]

        # delete() of a missing key is success, not an error — exercised
        # twice: once for a key that never existed, once for one already
        # deleted (idempotent).
        never_existed = new_key()
        await store.delete(never_existed)

        await store.delete(key)
        assert await store.stat(key) is None
        await store.delete(key)  # second delete: still success

    asyncio.run(_run())


def test_open_write_removes_the_partial_object_on_error(tmp_path: Path) -> None:
    store = LocalBlobStore(str(tmp_path / "blobs"))

    async def _run() -> None:
        key = new_key()

        class _Boom(RuntimeError):
            pass

        with pytest.raises(_Boom):
            async with store.open_write(key) as writer:
                await writer.write(b"partial")
                raise _Boom("mid-stream failure")

        assert await store.stat(key) is None
        full_path = os.path.join(store._root, key)  # type: ignore[attr-defined]
        assert not os.path.exists(full_path)

    asyncio.run(_run())
