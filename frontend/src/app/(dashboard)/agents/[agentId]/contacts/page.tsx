import { ComingNextState } from "@/components/states/ComingNextState";

export default function ContactsPage() {
  return (
    <main className="dashboard-main">
      <div className="page-header">
        <h1 className="page-header__title">Contacts</h1>
      </div>
      <ComingNextState
        title="Contact directory"
        description="Contact profiles, custom attributes, channel identity links, and safe anonymous-to-known merging with consent and deletion controls."
        phase="Phase 5 (activity, feedback, and the improvement loop)"
      />
    </main>
  );
}
