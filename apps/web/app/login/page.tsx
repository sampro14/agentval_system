"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { Banner, Card } from "@/components/ui";
import { teamApi } from "@/lib/api";

type Mode = "login" | "create" | "join" | "forgot" | "reset";

const TITLES: Record<Mode, string> = {
  login: "Log in",
  create: "Create a team",
  join: "Join your team",
  forgot: "Reset your password",
  reset: "Choose a new password",
};

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const invite = params.get("invite");
  const resetToken = params.get("reset");
  const [mode, setMode] = useState<Mode>(resetToken ? "reset" : invite ? "join" : "login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [teamName, setTeamName] = useState("");
  const [error, setError] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);

  const choosing = mode !== "login" && mode !== "forgot"; // a new password, so check its length
  const go = (next: Mode) => {
    setMode(next);
    setError("");
    setSent(false);
  };

  const send = async () => {
    if (mode === "login") return teamApi.login({ email, password });
    if (mode === "create") return teamApi.signup({ email, password, team_name: teamName });
    if (mode === "join") return teamApi.signup({ email, password, invite: invite ?? "" });
    return teamApi.reset(resetToken ?? "", password);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (choosing && password.length < 12) {
      setError("Use a password of at least 12 characters.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      if (mode === "forgot") {
        await teamApi.forgot(email);
        setSent(true);
        setBusy(false);
      } else {
        await send();
        router.replace("/evals"); // replace, so a used invite or reset link doesn't stay in the history
      }
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <div style={{ maxWidth: 400 }}>
      <Card title={TITLES[mode]}>
        <form onSubmit={submit} className="stack">
          {error ? <Banner tone="bad">{error}</Banner> : null}
          {sent ? <Banner tone="info">If this email has an account, a link is on its way. It works for one hour.</Banner> : null}
          {mode === "create" ? (
            <div>
              <label htmlFor="team">Team name</label>
              <input id="team" required maxLength={100} value={teamName} onChange={(e) => setTeamName(e.target.value)} />
            </div>
          ) : null}
          {mode !== "reset" ? (
            <div>
              <label htmlFor="email">Email</label>
              <input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
          ) : null}
          {mode !== "forgot" ? (
            <div>
              <label htmlFor="password">{choosing ? "Password (12 characters or more)" : "Password"}</label>
              <input
                id="password"
                type="password"
                autoComplete={choosing ? "new-password" : "current-password"}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
          ) : null}
          <div className="row">
            <button className="primary" disabled={busy}>
              {mode === "forgot" ? "Email me a link" : mode === "reset" ? "Save and log in" : TITLES[mode]}
            </button>
            {mode === "login" ? (
              <>
                <button type="button" onClick={() => go(invite ? "join" : "create")}>
                  {invite ? "Join with the invite" : "Create a team"}
                </button>
                <button type="button" onClick={() => go("forgot")}>
                  Forgot password
                </button>
              </>
            ) : (
              <button type="button" onClick={() => go("login")}>
                {mode === "forgot" || mode === "reset" ? "Back to log in" : "I have an account"}
              </button>
            )}
          </div>
        </form>
      </Card>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}
