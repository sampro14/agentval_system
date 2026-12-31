import Link from "next/link";
import { Banner, Card } from "@/components/ui";
import { needsLogin } from "@/lib/useTeam";

/** What a team page shows while it has no data: loading, an error, or the way to log in. */
export function TeamState({ error }: { error: Error | undefined }) {
  if (needsLogin(error)) {
    return (
      <Card title="Log in to see this">
        <Link href="/login">Log in or join a team</Link>
      </Card>
    );
  }
  return error ? <Banner tone="bad">{error.message}</Banner> : <span className="muted">Loading…</span>;
}
