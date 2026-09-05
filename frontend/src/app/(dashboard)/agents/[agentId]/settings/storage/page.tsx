import { workspaceStorageAction } from "../../build/data-sources/actions";
import { describeStorage } from "@/lib/storage-display";
import { formatBytes } from "@/lib/knowledge-source-display";
import { ErrorState } from "@/components/states/ErrorState";
import { WorkspaceStorageSummary } from "@/lib/types";

// §5 role gate for §12.7 workspace scope is admin+, but it is enforced entirely by the
// backend (INV-AUTHZ-0001 — membership/role is resolved on every {workspace_id} route). This
// page therefore does not pre-check the role client-side: it always attempts the call and,
// for a viewer/editor, the backend's real 403 (caught below as `ApiError`) renders through
// `ErrorState` with its support code intact — never a client-authored refusal message.
export default async function SettingsStoragePage() {
  let summary: WorkspaceStorageSummary;
  try {
    summary = await workspaceStorageAction();
  } catch (error) {
    return <ErrorState error={error} />;
  }

  // `percentLabel`/`fraction` come from the same `describeStorage` call, so the bar's fill
  // and the "unavailable"/"<1%" text next to it can never disagree at the extremes — there is
  // no second, separately-formatted read of `quota_bytes` in this file to drift out of sync.
  const { usedLabel, finalizedLabel, percentLabel, fraction } = describeStorage(summary);
  // The fill obeys the same rule `formatPercent` applies to the label ("<1%", never "0%" — a
  // workspace that has stored something should never look empty): a nonzero fraction carries a
  // modifier whose stylesheet rule gives it a minimum perceptible width. Without it a small
  // workspace (4 KB of a 1 GiB quota is 0.00038%) lays out as a zero-size box — invisible to a
  // person and, on a fresh database, to the browser suite (CI wave 2 [CI-G]). The inline width
  // stays the true fraction; only the floor is CSS.
  const fillClassName = fraction > 0 ? "storage-bar__fill storage-bar__fill--nonzero" : "storage-bar__fill";

  return (
    <div className="storage-card">
      <div className="storage-bar">
        <span>{percentLabel} used</span>
        <div className="storage-bar__track">
          <div className={fillClassName} style={{ width: `${fraction * 100}%` }} />
        </div>
      </div>
      <div className="storage-card__row">
        <span>{usedLabel}</span>
      </div>
      <div className="storage-card__row">
        <span>{finalizedLabel}</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Agent</th>
            <th>Stored files</th>
            <th>Versions</th>
          </tr>
        </thead>
        <tbody>
          {summary.by_agent.length === 0 ? (
            <tr>
              <td colSpan={3}>No agents with stored files in this workspace yet.</td>
            </tr>
          ) : (
            summary.by_agent.map((agent) => (
              <tr key={agent.agent_id}>
                <td>{agent.agent_id}</td>
                <td>{formatBytes(agent.finalized_bytes)}</td>
                <td>{agent.version_count}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
