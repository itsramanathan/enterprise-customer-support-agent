import { PageFailure } from "@/lib/types";

interface PageFailuresListProps {
  failures: PageFailure[] | undefined;
}

/**
 * Renders a crawl job's `progress.page_failures` (§15.8) — `{canonical_url, error_kind,
 * http_status}` per failed page. TASK-0015 guarantees `error_kind` is a member of the closed
 * `CRAWL_FAILURE_KINDS` vocabulary and NEVER a raw exception string or a resolved IP address
 * (`tests/api/test_url_crawl.py::test_page_failures_progress_never_contains_a_raw_exception_or_an_ip`).
 *
 * Renders every field as a plain text node — `canonical_url` is attacker-influenced content (a
 * page this service crawled, not something the workspace typed), so it is never an `<a href>`
 * and never raw/unescaped markup, same rule the retrieval-preview provenance row follows.
 *
 * `undefined`/empty renders nothing — not a fabricated "no failures" success line, since the
 * absence here is currently indistinguishable between "no failures" and "the backend hasn't
 * put `progress` on this job's wire shape yet" (TASK-0016.4 finding #3, reported to the
 * orchestrator: `_serialize_job` in `api/routes/knowledge.py` does not emit `progress` today).
 */
export function PageFailuresList({ failures }: PageFailuresListProps) {
  if (!failures || failures.length === 0) {
    return null;
  }

  return (
    <ul className="page-failures-list" data-testid="page-failures-list">
      {failures.map((failure, index) => (
        <li className="page-failures-list__item" data-testid="page-failures-list-item" key={index}>
          <span className="page-failures-list__url">{failure.canonical_url}</span>
          {" — "}
          <span className="page-failures-list__kind">{failure.error_kind}</span>
          {failure.http_status !== null ? (
            <span className="page-failures-list__status"> (HTTP {failure.http_status})</span>
          ) : null}
        </li>
      ))}
    </ul>
  );
}
