"""Cached wrapper around the harness's own verification engine (design.md §6).

`tools.harness.check.run_all` is the only thing in this system that can say
`verified` rather than `observed` — and over this repository it takes roughly
145 seconds. So it is never on the request path: the fast snapshot renders
immediately, this cache runs the engine in the background (or synchronously
for `--once --json`), and the UI states which HEAD the verification is `as of`.

The engine's writing mode is never requested. `run_all` is called with its
write flag explicitly false, that flag is not a parameter of any function
here, and `tests/controlplane/test_no_writes.py` fails the build if the
enabling literal appears anywhere under `tools/controlplane/` — including in a
comment like this one, which is why this paragraph spells it out in prose.
Enabling it would make the observer mutate the very ledger it reports on,
which is the one thing design.md §0 forbids outright.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

from tools.controlplane import gitview, ledger
from tools.controlplane.model import Unavailable, VerifierResult
from tools.harness import check

_NEVER_RUN = VerifierResult(
    available=False,
    reason="the verification engine has not been run in this process yet",
)


class VerifierCache:
    """One project's cached verification, keyed on (HEAD, newest ledger mtime).

    Both halves of the key matter: a commit changes HEAD, and an uncommitted
    ledger edit changes the mtime without changing HEAD. A result computed
    under either is no longer a statement about what is on disk now, and is
    reported as such rather than served stale-but-confident.
    """

    def __init__(self, *, repo_root: Path, harness_dir: Path) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.harness_dir = Path(harness_dir).resolve()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._result: VerifierResult = _NEVER_RUN
        self._key: tuple[str | None, float] | None = None
        self._started_at: str | None = None

    # --- key ------------------------------------------------------------

    def current_key(self) -> tuple[str | None, float]:
        return (
            gitview.current_head(self.repo_root),
            ledger.max_ledger_mtime(self.harness_dir),
        )

    # --- reading --------------------------------------------------------

    def result(self) -> VerifierResult:
        """The cached result, or an `unavailable` explaining why there is none.

        A result computed for a different HEAD is NOT returned as if it were
        current: the caller is told the engine's answer is behind, with the
        sha it was computed at, so the UI can say `as of <sha>` honestly.
        """
        with self._lock:
            result, key, started = self._result, self._key, self._started_at
            running = self._thread is not None and self._thread.is_alive()

        if running:
            return VerifierResult(
                available=False,
                reason=f"verification engine is running (started {started})",
            )
        if key is None:
            return result
        head, mtime = self.current_key()
        if head != key[0]:
            return VerifierResult(
                available=False,
                reason=(
                    f"HEAD has moved since the verification engine last ran "
                    f"(verified at {key[0]}, now {head})"
                ),
                head_sha=key[0] or Unavailable("HEAD could not be resolved"),
                ran_at=result.ran_at,
                blocking=result.blocking,
                warnings=result.warnings,
                findings_by_record=result.findings_by_record,
                findings=result.findings,
            )
        if mtime > key[1]:
            return VerifierResult(
                available=False,
                reason="the ledger has been edited since the verification engine last ran",
                head_sha=key[0] or Unavailable("HEAD could not be resolved"),
                ran_at=result.ran_at,
            )
        return result

    # --- running --------------------------------------------------------

    def refresh_sync(self) -> VerifierResult:
        """Run the engine now and cache the result. Used by `--once --json`."""
        key = self.current_key()
        started = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._started_at = started
        result = self._run(key)
        with self._lock:
            self._result = result
            self._key = key
        return result

    def start_background(self) -> None:
        """Run the engine on a daemon thread if one is not already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._started_at = datetime.now(timezone.utc).isoformat()
            thread = threading.Thread(
                target=self._background, name="controlplane-verifier", daemon=True
            )
            self._thread = thread
        thread.start()

    def join(self, timeout: float | None = None) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _background(self) -> None:
        key = self.current_key()
        result = self._run(key)
        with self._lock:
            self._result = result
            self._key = key

    def _run(self, key: tuple[str | None, float]) -> VerifierResult:
        """Invoke the engine read-only. Any exception becomes `unavailable`.

        `harness_dir` and `repo_root` are both passed explicitly: `run_all`'s
        defaults are module constants pointing at the checkout `tools.harness`
        was imported from, which for a multi-project control plane is the
        wrong repository for every project but one.
        """
        ran_at = datetime.now(timezone.utc).isoformat()
        try:
            findings = check.run_all(
                self.harness_dir, write=False, repo_root=self.repo_root
            )
        except Exception as exc:  # noqa: BLE001 — a crashed engine is a state, not a stack trace
            return VerifierResult(
                available=False,
                reason=f"the verification engine raised: {exc}",
                ran_at=ran_at,
            )

        by_record: dict[str, tuple[str, ...]] = {}
        blocking = warnings = 0
        rows: list[tuple[bool, str, str, str]] = []
        for finding in findings:
            rows.append((finding.blocking, finding.check_id, finding.record, finding.message))
            if finding.blocking:
                blocking += 1
                # Only blocking findings may overlay a task to NEEDS_HUMAN
                # (design.md §3.9); a warning is displayed, never promoted.
                by_record[finding.record] = by_record.get(finding.record, ()) + (
                    finding.check_id,
                )
            else:
                warnings += 1

        return VerifierResult(
            available=True,
            reason="",
            head_sha=key[0] or Unavailable("HEAD could not be resolved"),
            ran_at=ran_at,
            blocking=blocking,
            warnings=warnings,
            findings_by_record=by_record,
            findings=tuple(rows),
        )
