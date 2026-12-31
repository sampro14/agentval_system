// Typed client for the AgentEval API. The browser calls it directly (CORS is enabled on the API side).
// A replay build (NEXT_PUBLIC_REPLAY=1) reads recorded runs from static files instead: see lib/replay.ts.

import { ApiError } from "./errors";
import { replayApi } from "./replay";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8001";
export const REPLAY = process.env.NEXT_PUBLIC_REPLAY === "1";
/** A dashboard for a public server (AGENTEVAL_HOSTED=true), which has no benchmark runs. */
export const HOSTED = process.env.NEXT_PUBLIC_HOSTED === "1";

export { ApiError };

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Json = any; // event outputs are free-form JSON produced by the agents

export interface Run {
  id: string;
  task: string;
  task_id: string | null;
  suite?: string | null;
  workflow: string;
  provider: string | null;
  model: string | null;
  status: string;
  error: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  total_tokens: number | null;
  total_cost?: number | null; // USD at list price; missing in runs recorded before costs were tracked
  total_latency_ms: number | null;
  final_score: number | null;
  acceptance_passed: number | null;
}

export interface TokenUsage {
  input: number;
  output: number;
  llm_calls: number;
  cost_usd?: number | null;
}

export interface AgentEvent {
  id: string;
  seq: number;
  agent_name: string;
  event_type: string;
  status: string;
  output: Record<string, Json>;
  latency_ms: number;
  token_usage: TokenUsage;
  created_at: string;
}

export interface Failure {
  id: string;
  stage: string;
  category: string;
  root_cause: string;
  confidence: number;
  evidence: string[];
  recommended_action: string | null;
  attribution_method: string | null;
  resolved: boolean;
}

export interface Metric {
  metric: string;
  score: number;
  evaluator: string;
}

export interface Task {
  id: string;
  title: string;
  difficulty: string;
  tags: string[];
  task: string;
  requirements: string[];
}

export interface Provider {
  name: string;
  default_model: string;
  configured: boolean;
  key_env_vars: string[];
}

export interface StageRow {
  agent: string;
  ran: boolean;
  ok: boolean | null;
  event_type: string | null;
  latency_ms: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
}

export interface Exchange {
  system: string;
  prompt: string;
  response: string;
  input_tokens: number;
  output_tokens: number;
  model: string;
}

export interface StageResult {
  agent: string;
  task_id: string;
  ok: boolean;
  error: string | null;
  notes: string[];
  started_fresh: boolean;
  event: {
    agent: string;
    event_type: string;
    status: string;
    output: Record<string, Json>;
    latency_ms: number;
    token_usage: TokenUsage;
  };
  transcript: Exchange[];
  scorecard?: Scorecard | null;
}

/** Research: what the agent read, scored against the task's ground truth. */
export interface RetrievalScorecard {
  kind: "retrieval";
  recall: number;
  precision: number;
  selected: string[];
  needed: string[];
  found: string[];
  missed: string[];
  helpful_hits: string[];
  irrelevant: string[];
}

/** Coder: the draft scored against the hidden acceptance test, and against the plan. */
export interface DraftScorecard {
  kind: "draft";
  acceptance_passed: boolean;
  acceptance_tests_passed: number;
  acceptance_tests_total: number;
  files_written: string[];
  planned_not_written: string[];
  written_not_planned: string[];
}

export type Scorecard = RetrievalScorecard | DraftScorecard;

export interface NewRun {
  task_id: string;
  provider?: string;
  model?: string;
  max_repair_iterations: number;
}

export interface CostBucket {
  name: string;
  cost_usd: number;
  tokens: number;
  count: number;
  unpriced: number;
}

export interface Costs {
  days: number;
  total_cost_usd: number;
  runs: number;
  unpriced_runs: number;
  solved_runs: number;
  cost_per_solved_usd: number | null;
  by_day: CostBucket[];
  by_model: CostBucket[];
  by_task: CostBucket[];
  by_agent: CostBucket[];
}

export interface Suite {
  name: string;
  provider: string | null;
  model: string | null;
  created_at: string;
  tasks: string[];
  runs: number;
  finished: number;
  passed: number;
  total_cost_usd: number | null;
}

export interface SuiteSide {
  runs: number;
  passed: number;
  errors: number;
  mean_cost_usd: number | null;
  mean_tokens: number | null;
  mean_latency_ms: number | null;
  failures: Record<string, number>;
}

export interface Comparison {
  verdict: "incomplete" | "provider_errors" | "no_signal" | "regressed" | "possible_regression" | "ok";
  p_value: number;
  tasks: {
    task_id: string;
    baseline_passed: number;
    baseline_runs: number;
    candidate_passed: number;
    candidate_runs: number;
    p_value: number;
    status: "regressed" | "worse" | "same" | "better";
  }[];
  baseline: SuiteSide;
  candidate: SuiteSide;
  only_in_baseline: string[];
  only_in_candidate: string[];
  unfinished_runs: string[];
}

export interface Me {
  email: string;
  team: string;
  role: Role;
}

export type Role = "owner" | "member";

export interface Team {
  name: string;
  members: { id: string; email: string; role: Role; created_at: string }[];
  keys: ApiKey[];
  alerts_on: boolean;
  alert_hosts: string[];
  /** This calendar month. A limit of 0 means there is none. */
  usage: { spans: number; span_limit: number; evals: number; eval_limit: number };
  trace_retention_days: number;
}

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  created_at: string;
}

export interface Eval {
  id: string;
  suite: string;
  git_sha: string | null;
  is_baseline: boolean;
  runs: number;
  passed: number;
  cost_usd: number | null;
  verdict: Comparison["verdict"] | null;
  created_at: string;
}

export interface Diagnosis {
  category: string;
  cause: string;
  step: number | null;
}

export interface AgentStep {
  kind: "llm" | "tool";
  name: string;
  latency_ms: number;
  error: string | null;
  input: string;
  output: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
}

export interface EvalResult {
  case: string;
  attempt: number;
  passed: boolean;
  message: string;
  error: string | null;
  output: string;
  latency_ms: number;
  cost_usd: number | null;
  failure: Diagnosis | null;
  steps: AgentStep[];
}

export interface EvalDetail extends Eval {
  comparison: Comparison | null;
  results: EvalResult[];
}

export interface Trace {
  trace_id: string;
  name: string;
  service: string;
  started_at: string;
  latency_ms: number;
  llm_calls: number;
  tool_calls: number;
  tokens: number | null;
  cost_usd: number | null;
  error: string | null;
  problem: Diagnosis | null;
}

export interface TraceDetail extends Trace {
  steps: AgentStep[];
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init });
  } catch {
    throw new ApiError(`Cannot reach the API at ${API_URL}. Is it running?`, 0);
  }
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* keep the status text */
    }
    throw new ApiError(detail, response.status);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

const post = <T>(path: string, body: unknown) =>
  request<T>(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });

const liveApi = {
  runs: (limit = 50) => request<Run[]>(`/api/v1/runs?limit=${limit}`),
  run: (id: string) => request<Run>(`/api/v1/runs/${id}`),
  trajectory: (id: string, afterSeq = 0) =>
    request<AgentEvent[]>(`/api/v1/runs/${id}/trajectory?after_seq=${afterSeq}`),
  failures: (id: string) => request<Failure[]>(`/api/v1/runs/${id}/failures`),
  evaluation: (id: string) => request<Metric[]>(`/api/v1/runs/${id}/evaluation`),
  createRun: (body: NewRun) => post<Run>("/api/v1/runs", body),
  costs: (days: number) => request<Costs>(`/api/v1/costs?days=${days}`),
  suites: () => request<Suite[]>("/api/v1/suites"),
  compareSuites: (baseline: string, candidate: string) =>
    request<Comparison>(`/api/v1/suites/compare?${new URLSearchParams({ baseline, candidate })}`),
  tasks: () => request<Task[]>("/api/v1/tasks"),
  providers: () => request<Provider[]>("/api/v1/providers"),
  stageStatus: (taskId: string) =>
    request<{ task_id: string; agents: StageRow[] }>(`/api/v1/dev/stages/${taskId}`),
  stageResult: (taskId: string, agent: string) =>
    request<StageResult>(`/api/v1/dev/stages/${taskId}/${agent}`),
  runStage: (body: { agent: string; task_id: string; provider?: string; model?: string; fresh?: boolean }) =>
    post<StageResult>("/api/v1/dev/stages", body),
};

/** The team server. These calls carry the login cookie; a 401 means "log in first". */
const team = <T>(path: string, body?: unknown) =>
  request<T>(`/api/v1${path}`, {
    credentials: "include",
    ...(body === undefined
      ? {}
      : { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }),
  });

export const teamApi = {
  me: () => team<Me>("/auth/me"),
  login: (body: { email: string; password: string }) => team<Me>("/auth/login", body),
  signup: (body: { email: string; password: string; team_name?: string; invite?: string }) =>
    team<Me>("/auth/signup", body),
  forgot: (email: string) => team<{ detail: string }>("/auth/forgot", { email }),
  reset: (token: string, password: string) => team<Me>("/auth/reset", { token, password }),
  changePassword: (current: string, password: string) => team<Me>("/auth/password", { current, password }),
  setRole: (id: string, role: Role) => team<void>(`/team/members/${id}/role`, { role }),
  removeMember: (id: string) => team<void>(`/team/members/${id}/remove`, {}),
  resetLink: (id: string) => team<{ url: string }>(`/team/members/${id}/reset`, {}),
  deleteTeam: (password: string) => team<void>("/team/delete", { password }),
  logout: () => team<void>("/auth/logout", {}),
  team: () => team<Team>("/team"),
  createKey: (name: string) => team<ApiKey & { key: string }>("/team/keys", { name }),
  revokeKey: (id: string) => team<void>(`/team/keys/${id}/revoke`, {}),
  invite: () => team<{ url: string }>("/team/invites", {}),
  setAlerts: (url: string | null) => team<void>("/team/alerts", { url }),
  evals: () => team<Eval[]>("/evals"),
  eval: (id: string) => team<EvalDetail>(`/evals/${encodeURIComponent(id)}`),
  setBaseline: (id: string) => team<void>(`/evals/${encodeURIComponent(id)}/baseline`, {}),
  traces: () => team<Trace[]>("/traces"),
  trace: (id: string) => team<TraceDetail>(`/traces/${encodeURIComponent(id)}`),
};

export const api: typeof liveApi = REPLAY ? replayApi : liveApi;

export const TERMINAL_STATUSES = ["succeeded", "recovered", "failed", "error"];
export const isTerminal = (status: string) => TERMINAL_STATUSES.includes(status);
