"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { TeamState } from "@/components/TeamState";
import { Banner, Card } from "@/components/ui";
import { teamApi, type Role } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import { useTeam } from "@/lib/useTeam";

function UsageRow({ label, used, limit }: { label: string; used: number; limit: number }) {
  const full = limit > 0 && used >= limit;
  return (
    <tr>
      <td>{label}</td>
      <td className="num">
        {used.toLocaleString()} {limit ? `of ${limit.toLocaleString()}` : "(no limit)"}
        {full ? " · limit reached, new ones are refused" : ""}
      </td>
    </tr>
  );
}

export default function TeamPage() {
  const router = useRouter();
  const { data: team, error, reload } = useTeam("team", teamApi.team);
  const { data: me } = useTeam("me", teamApi.me);
  const [problem, setProblem] = useState("");
  const [keyName, setKeyName] = useState("");
  const [newKey, setNewKey] = useState("");
  const [invite, setInvite] = useState("");
  const [resetLink, setResetLink] = useState<{ email: string; url: string }>();
  const [webhook, setWebhook] = useState("");
  const [passwords, setPasswords] = useState({ current: "", next: "" });
  const [notice, setNotice] = useState("");
  const [deletePassword, setDeletePassword] = useState("");
  if (!team || !me) return <TeamState error={error} />;
  const isOwner = me.role === "owner";

  const act = async (action: () => Promise<void>) => {
    setProblem("");
    setNotice("");
    try {
      await action();
      reload();
    } catch (e) {
      setProblem((e as Error).message);
    }
  };
  const createKey = (event: FormEvent) => {
    event.preventDefault();
    act(async () => {
      setNewKey((await teamApi.createKey(keyName)).key);
      setKeyName("");
    });
  };
  const saveAlerts = (event: FormEvent) => {
    event.preventDefault();
    act(async () => {
      await teamApi.setAlerts(webhook);
      setWebhook("");
    });
  };
  const revoke = (id: string, name: string) => {
    if (window.confirm(`Revoke "${name}"? Anything using this key stops working at once.`)) act(() => teamApi.revokeKey(id));
  };

  const setRole = (id: string, role: Role) => act(() => teamApi.setRole(id, role));
  const remove = (id: string, email: string) => {
    if (window.confirm(`Remove ${email}? This deletes their account.`)) {
      act(async () => {
        await teamApi.removeMember(id);
        setResetLink(undefined); // it may be a link for the person just removed
      });
    }
  };
  const changePassword = (event: FormEvent) => {
    event.preventDefault();
    act(async () => {
      await teamApi.changePassword(passwords.current, passwords.next);
      setPasswords({ current: "", next: "" });
      setNotice("Password changed. Your other devices are logged out.");
    });
  };
  const deleteTeam = async (event: FormEvent) => {
    event.preventDefault();
    if (!window.confirm(`Delete ${team.name}, its members, evaluations and traces? This can't be undone.`)) return;
    try {
      await teamApi.deleteTeam(deletePassword);
      router.push("/login");
    } catch (e) {
      setProblem((e as Error).message);
    }
  };

  return (
    <>
      <div className="row" style={{ marginBottom: 16 }}>
        <h1 style={{ margin: 0 }}>{team.name}</h1>
        <span className="spacer" />
        <button type="button" onClick={() => act(teamApi.logout).then(() => router.push("/login"))}>
          Log out
        </button>
      </div>
      {problem ? <Banner tone="bad">{problem}</Banner> : null}
      {notice ? <Banner tone="info">{notice}</Banner> : null}
      <div className="stack">
        <Card title="API keys">
          <p className="muted" style={{ marginTop: 0 }}>
            Your agents and CI use these to send evaluations and traces. A key can&apos;t read anything back.
          </p>
          {newKey ? (
            <Banner tone="warn">
              Copy this key now, it won&apos;t be shown again: <code>{newKey}</code>
            </Banner>
          ) : null}
          {team.keys.length ? (
            <table>
              <tbody>
                {team.keys.map((k) => (
                  <tr key={k.id}>
                    <td>{k.name}</td>
                    <td className="mono">{k.prefix}…</td>
                    <td className="muted">created {timeAgo(k.created_at)}</td>
                    <td className="num">
                      {isOwner ? (
                        <button type="button" onClick={() => revoke(k.id, k.name)}>
                          Revoke
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {isOwner ? <form className="row" onSubmit={createKey} style={{ marginTop: 12 }}>
            <input aria-label="Key name" placeholder="Name, for example CI" required maxLength={100} style={{ flex: 1 }} value={keyName} onChange={(e) => setKeyName(e.target.value)} />
            <button className="primary">Create key</button>
          </form> : <p className="muted">Ask a team owner for a key.</p>}
        </Card>
        <Card title="Alerts">
          <p className="muted" style={{ marginTop: 0 }}>
            {team.alerts_on
              ? "On: regressions are posted to your Slack channel."
              : !isOwner
                ? "Off. A team owner can turn them on."
                : `Off. Paste a Slack incoming webhook (${team.alert_hosts.join(", ")}) to hear about regressions.`}
          </p>
          {!isOwner ? null : team.alerts_on ? (
            <button type="button" onClick={() => act(() => teamApi.setAlerts(null))}>
              Turn off
            </button>
          ) : (
            <form className="row" onSubmit={saveAlerts}>
              <input aria-label="Slack webhook URL" type="url" required placeholder="https://hooks.slack.com/services/…" style={{ flex: 1 }} value={webhook} onChange={(e) => setWebhook(e.target.value)} />
              <button className="primary">Send a test and turn on</button>
            </form>
          )}
        </Card>
        <Card title="Members">
          <table style={{ marginBottom: 12 }}>
            <tbody>
              {team.members.map((m) => (
                <tr key={m.id}>
                  <td>{m.email}</td>
                  <td className="muted">{m.role}</td>
                  <td>
                    {isOwner && m.email !== me.email ? (
                      <div className="row" style={{ justifyContent: "flex-end" }}>
                        <button type="button" onClick={() => setRole(m.id, m.role === "owner" ? "member" : "owner")}>
                          Make {m.role === "owner" ? "member" : "owner"}
                        </button>
                        {m.role === "member" ? (
                          <button
                            type="button"
                            onClick={() => act(async () => setResetLink({ email: m.email, url: (await teamApi.resetLink(m.id)).url }))}
                          >
                            Reset password
                          </button>
                        ) : null}
                        <button type="button" onClick={() => remove(m.id, m.email)}>
                          Remove
                        </button>
                      </div>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {resetLink ? (
            <Banner tone="info">
              Send this link to {resetLink.email}. It works once, for 1 hour: <code style={{ overflowWrap: "anywhere" }}>{resetLink.url}</code>
            </Banner>
          ) : null}
          {invite ? (
            <Banner tone="info">
              Send this link to one person. It works once, for 7 days: <code style={{ overflowWrap: "anywhere" }}>{invite}</code>
            </Banner>
          ) : null}
          {isOwner ? (
            <button type="button" onClick={() => act(async () => setInvite((await teamApi.invite()).url))}>
              Create an invite link
            </button>
          ) : null}
        </Card>
        <Card title="Usage this month">
          <table>
            <tbody>
              <UsageRow label="Evaluations" used={team.usage.evals} limit={team.usage.eval_limit} />
              <UsageRow label="Trace spans" used={team.usage.spans} limit={team.usage.span_limit} />
            </tbody>
          </table>
          <p className="muted" style={{ marginBottom: 0 }}>
            {team.trace_retention_days ? `Traces are deleted after ${team.trace_retention_days} days.` : "Traces are kept until you delete the team."}{" "}
            Evaluations are kept.
          </p>
        </Card>
        <Card title="Your password">
          <form className="row" onSubmit={changePassword}>
            <input aria-label="Current password" type="password" autoComplete="current-password" required placeholder="Current" style={{ flex: 1 }} value={passwords.current} onChange={(e) => setPasswords({ ...passwords, current: e.target.value })} />
            <input aria-label="New password" type="password" autoComplete="new-password" required minLength={12} placeholder="New, 12 characters or more" style={{ flex: 1 }} value={passwords.next} onChange={(e) => setPasswords({ ...passwords, next: e.target.value })} />
            <button className="primary">Change</button>
          </form>
        </Card>
        {isOwner ? (
          <Card title="Delete this team">
            <p className="muted" style={{ marginTop: 0 }}>
              Deletes the team, every member&apos;s account, and all evaluations and traces. This can&apos;t be undone.
            </p>
            <form className="row" onSubmit={deleteTeam}>
              <input aria-label="Your password, to confirm" type="password" autoComplete="current-password" required placeholder="Your password" style={{ flex: 1 }} value={deletePassword} onChange={(e) => setDeletePassword(e.target.value)} />
              <button>Delete team</button>
            </form>
          </Card>
        ) : null}
      </div>
    </>
  );
}
