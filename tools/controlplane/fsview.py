"""Read-only filesystem queries — the git-free counterpart to `gitview.py`.

Everything here only stats files; nothing creates, opens-for-write, or
deletes anything (`tests/controlplane/test_no_writes.py` enforces that
mechanically over this whole package).
"""

from __future__ import annotations

import os
from pathlib import Path


def max_mtime(root: Path) -> float | None:
    """The newest mtime (POSIX seconds) of any file under `root`, recursive.

    `None` when `root` does not exist or contains no files — never `0.0`,
    which would look like a real (very old) timestamp to a caller that
    forgot to check.
    """
    if not root.exists():
        return None
    newest: float | None = None
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                mtime = entry.stat(follow_symlinks=False).st_mtime
                newest = mtime if newest is None else max(newest, mtime)
            except OSError:
                continue
    return newest
