// Phase 0 seeds exactly one demo workspace (per §6), keyed by the UUID the API's seed script
// writes — not a display name. Real workspace selection arrives with the Phase 1
// identity/tenancy backend — until then every session operates on this one.
//
// Server-only (no NEXT_PUBLIC_ prefix): every caller (src/app/(dashboard)/agents/page.tsx,
// [agentId]/layout.tsx, playground/overview/page.tsx) is a server component, so this is read
// fresh from process.env at request time rather than inlined into the client bundle at build.
export const DEMO_WORKSPACE_ID =
  process.env.DEMO_WORKSPACE_ID ?? "00000000-0000-0000-0000-000000000001";
