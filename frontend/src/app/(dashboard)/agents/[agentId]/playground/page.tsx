import { redirect } from "next/navigation";

export default async function PlaygroundIndexPage({ params }: { params: Promise<{ agentId: string }> }) {
  const { agentId } = await params;
  redirect(`/agents/${agentId}/playground/overview`);
}
