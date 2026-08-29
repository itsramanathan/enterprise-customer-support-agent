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

  const { usedLabel, finalizedLabel, percentLabel, fraction } = describeStorage(summary);

  return (
    <div className="storage-card">
      <div className="storage-bar">
        <span>
          {percentLabel} of {formatBytes(summary.quota_bytes)} used
        </span>
        <div className="storage-bar__track">
          <div className="storage-bar__fill" style={{ width: `${fraction * 100}%` }} />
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
          {summary.by_agent.map((agent) => (
            <tr key={agent.agent_id}>
              <td>{agent.agent_id}</td>
              <td>{formatBytes(agent.finalized_bytes)}</td>
              <td>{agent.version_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
