"""Proof for INV-DB-0001: an Alembic revision that has already been applied
must never be edited in place — a schema change on top of it requires a
new revision file.

This is the exact failure the invariant was written for: migration 0002 was
edited after `alembic_version` already recorded it as applied, so the
database believed the revision had run while the file on disk (and the
columns it was supposed to create) had moved on. A live-database check can't
catch this offline, and the existing unit tests use a fake repository that
never touches Alembic at all — so the only thing that can catch an edited,
already-applied revision in CI is comparing today's file against a hash
recorded when it was first written.

Runs fully offline: it compares files under migrations/versions/ against a
manifest of sha256 hashes recorded here, never against a live database.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"

# revision_id -> sha256 of the file's exact bytes, recorded the moment each
# revision was first written. A revision already in this manifest must never
# change; recompute and add an entry here only for a brand-new revision.
MANIFEST: dict[str, str] = {
    "0001": "166e7d1475ea502b6ff35629dc095c6cc12ebaaa12157a15b0c38d553e35a02a",
    "0002": "c980a3dfa40635f8b83c3ac5e897968045a1493bcf9558f67164e740d6fb0077",
    "0003": "208877fdfe0e5847fa8cc4c78d9259d75f0adc6371099a41d9cd0d33fc552f2d",
    "0004": "7c62b13440983e465b8c9cb9a22473d736e4c968c6257feb6ef116bd4e61e190",
    "0005": "4e4a5576b3a56437f8d24b4bd18dc7a2a24088a93bf163d448d0aef9f5f52075",
    "0006": "c888187e4735380c9585ec77990fae8ba8c1d832e401d2e55a421d433afe9c15",
    "0007": "afedf8bf2fdb13dfffbe154dffb5a2edc619ec5bde7485633298a695b2e8acd9",
    # In-task revision (TASK-0010 group b2, contracts §11.1): 0008 gained
    # a `queue` column before ever passing a gate — see that migration's
    # own docstring for why editing in place (rather than a new revision)
    # is correct here.
    "0008": "5f838c8f156ad00068e6dc8bfb80d7a234e5f5c76f0ab273f81983defb6034b1",
    # In-task revision (TASK-0011 group d, contracts §12.1's dated
    # revision 2026-08-29, EXP-0012): 0009 had passed no gate yet, so
    # ux_ingestion_jobs_one_open_reconcile was edited in place from a
    # kind-only expression index to a (kind, queue) partial index — see
    # that migration's own docstring for why editing in place (rather
    # than a new revision) is correct here.
    "0009": "d3bca468ea68cd8645a6c1cbbae48822e85cfe91d9449c5b45f29e9d8a8349c0",
    # TASK-0012 group (a) (contracts §13.1, ADR 0041 §2.1): scan metadata
    # columns, ingestion_jobs kind='rescan', and the one-shot content
    # write allowance — see that migration's own docstring.
    "0010": "aecfe29a9522f28a6ba2d0e6448d569ed4772072968b1da0ee48c88b86146863",
    # TASK-0015 subtask .2 (contracts §15.1/§15.2, ADR 0042): the URL
    # snapshot model — knowledge_pages, knowledge_page_versions with its
    # own guard trigger, knowledge_source_version_pages, the nullable
    # knowledge_chunks.page_version_id, the sync-state and crawl_config
    # columns, and the source_type CHECK widened to admit 'url'. See that
    # migration's own docstring.
    # In-task revision (owner decision relayed 2026-08-30): 0011 gained
    # ck_knowledge_sources_crawl_config_pairs_with_url before ever passing
    # a gate — the same in-place precedent 0008 and 0009 record above. See
    # that migration's own docstring for why the pairing is an equivalence.
    "0011": "62df21cba94b2cda002502e75471eae2bb847227a9c783600b1d9e7d74da4fd4",
}

_REVISION_RE = re.compile(r'^revision:\s*str\s*=\s*"([^"]+)"', re.MULTILINE)


def _revision_id(path: Path) -> str:
    match = _REVISION_RE.search(path.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"{path} has no `revision: str = \"...\"` assignment to identify it by")
    return match.group(1)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_revisions(versions_dir: Path, manifest: dict[str, str]) -> tuple[list[str], list[str]]:
    """Compare every revision file under `versions_dir` against `manifest`.

    Returns (mutated, new):
      mutated - revision ids in the manifest whose file hash no longer
                matches — an already-recorded revision was edited in place.
      new     - revision ids present on disk but absent from the manifest —
                normal forward progress, not a failure, but the developer
                still needs to add them.
    """
    mutated: list[str] = []
    new: list[str] = []
    for path in sorted(versions_dir.glob("*.py")):
        revision_id = _revision_id(path)
        current_hash = _sha256(path)
        if revision_id not in manifest:
            new.append(revision_id)
        elif manifest[revision_id] != current_hash:
            mutated.append(revision_id)
    return mutated, new


def test_every_revision_on_disk_is_pinned_in_the_manifest():
    """structural-only: this module's own docstring states the design —
    INV-DB-0001 "runs fully offline... compares files under migrations/
    versions/ against a manifest of sha256 hashes recorded here, never
    against a live database" — deliberately, since a live-database check
    cannot catch an already-applied revision edited in place (see this
    module's header). There is no runtime path to exercise: the guarantee
    IS a static-artifact comparison, by design. The two `tmp_path` tests
    below in this same module (test_new_revision_not_in_manifest_is_
    forward_progress_not_a_failure, test_editing_a_recorded_revision_is_
    detected_as_mutated) are the closest thing to a behavioural sibling
    this guarantee can have — genuine unit tests of `check_revisions`'s
    own detection algorithm against controlled synthetic input — but they
    ALSO classify structural under this rule (same read-then-assert shape,
    no product-code import to call), so they cannot serve as an automatic
    pairing partner; each carries its own marker below instead. (fix 12b)

    A revision missing from MANIFEST is invisible to the immutability
    check: `check_revisions` sorts it into `new`, and the mutation test
    discards that half of the tuple, so an unpinned revision can be edited
    in place with the whole suite green.

    That is not hypothetical — it is how `0003_identity_tenancy_audit`
    (users, workspace_memberships, audit_events, i.e. the schema the entire
    tenancy boundary rests on) went unprotected while 0001, 0002 and 0004
    were pinned. Discovering it required a human reading the manifest, which
    is exactly the kind of check that should not depend on someone looking.

    In this repo every revision on disk is applied — the compose `migrate`
    service runs them on startup — so "on disk but unpinned" always means
    "applied but unprotected".
    """
    _mutated, new = check_revisions(VERSIONS_DIR, MANIFEST)
    assert new == [], (
        f"revision(s) {new} exist on disk but are absent from MANIFEST, so "
        "INV-DB-0001 is not enforced for them and they could be edited in "
        "place undetected. Record each one's sha256 in MANIFEST."
    )


def test_no_applied_revision_has_been_edited_since_recorded():
    """structural-only: same reason as
    test_every_revision_on_disk_is_pinned_in_the_manifest above."""
    mutated, _new = check_revisions(VERSIONS_DIR, MANIFEST)
    assert mutated == [], (
        f"revision(s) {mutated} no longer match the hash recorded in MANIFEST — "
        "an already-applied Alembic revision was edited in place. Add a NEW "
        "revision file for the schema change instead of editing this one."
    )


def test_new_revision_not_in_manifest_is_forward_progress_not_a_failure(tmp_path):
    """structural-only: a genuine unit test of `check_revisions`'s own
    detection algorithm against controlled synthetic files — as close to
    "behavioural" as this offline-by-design guarantee gets — but
    `check_revisions` is a same-module helper, not an import from
    `tools.harness.*`/`enterprise_support_agent.*`, so it does not satisfy
    the rule's behavioural-call half. See
    test_every_revision_on_disk_is_pinned_in_the_manifest's docstring
    above for the fuller reasoning. (fix 12b)"""
    versions_dir = tmp_path / "versions"
    versions_dir.mkdir()
    (versions_dir / "0001_first.py").write_text('revision: str = "0001"\n', encoding="utf-8")
    manifest = {"0001": _sha256(versions_dir / "0001_first.py")}
    (versions_dir / "0002_second.py").write_text('revision: str = "0002"\n', encoding="utf-8")

    mutated, new = check_revisions(versions_dir, manifest)

    assert mutated == []  # the recorded revision is untouched
    assert new == ["0002"]  # the new one is flagged separately, not as a mutation


def test_editing_a_recorded_revision_is_detected_as_mutated(tmp_path):
    """structural-only: same reason as
    test_new_revision_not_in_manifest_is_forward_progress_not_a_failure
    above."""
    versions_dir = tmp_path / "versions"
    versions_dir.mkdir()
    revision_path = versions_dir / "0001_first.py"
    revision_path.write_text('revision: str = "0001"\noriginal = True\n', encoding="utf-8")
    manifest = {"0001": _sha256(revision_path)}

    revision_path.write_text('revision: str = "0001"\noriginal = False\n', encoding="utf-8")
    mutated, new = check_revisions(versions_dir, manifest)

    assert mutated == ["0001"]
    assert new == []
