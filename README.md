<div align="center">

# AgentEval

**Find out which change broke your AI agent, why, and what it costs.**

Works with any agent you can call from Python, whatever the framework or model.

[![CI](https://github.com/sampro14/agentval_system/actions/workflows/ci.yml/badge.svg)](https://github.com/sampro14/agentval_system/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/agenteval-ci)](https://pypi.org/project/agenteval-ci/)
![Python](https://img.shields.io/badge/python-3.10+-blue?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)

**[See it catch a bad pull request](https://github.com/sampro14/agentval_system/tree/main/examples/pull_request_demo)** · [Test your own agent](#test-your-own-agent) · [GitHub Actions](#in-github-actions) · [For teams](#for-a-team-history-production-traces-and-alerts) · [Self-hosting](#hosting-it-for-customers) · [Built-in benchmark](#the-built-in-benchmark)

</div>

```bash
pip install agenteval-ci
```

Someone changes one line of a support agent's prompt to "Be careful with refunds". It looks fine in review. AgentEval runs
the agent before and after, and fails the pull request:

```
task                        baseline  candidate       p  status
Please refund order 123        10/10       0/10   0.000  regressed
Please refund order 456        10/10      10/10   1.000  same
Where is order 456 ?           10/10       9/10   0.500  worse

Regression: the drop is larger than chance would explain.

Why runs failed:
  Please refund order 123: WRONG_TOOL (10 of 10 failed runs)
      step 4: called escalate_to_human where passing runs call issue_refund
```

That is shortened output from the [pull request demo](https://github.com/sampro14/agentval_system/tree/main/examples/pull_request_demo),
which you can run without an API key.

- **Tells a real drop from bad luck.** Agents are random, so each case runs several times and a statistical test decides.
- **Says why.** It compares failed runs with passing ones and names the step where they part.
- **Checks what the agent did, not only what it said**, such as whether the refund tool was really called.
- **Watches cost.** Fail a pull request that makes each run more expensive.
- **Private by default.** It runs on your machine or in your CI. Nothing is uploaded unless you connect a server.

## Test your own agent

AgentEval works on any agent you can call from Python. Install it (Python 3.10+, no dependencies, no account):

```bash
pip install agenteval-ci
```

The package is `agenteval-ci`; the import and the command are both `agenteval`.

Write down what your agent must get right, in `evals.py`:

```python
import agenteval
from agenteval import Case, evaluate

@agenteval.tool                      # records each call to your tools
def issue_refund(order_id: str, amount: float) -> str: ...

evaluate(
    my_agent,                        # any function, sync or async: input -> output
    [
        Case("Refund order 123", check=lambda reply: "refunded" in reply, must_call=["issue_refund"]),
        Case("Where is order 456?", expected="Order 456 is shipped."),
    ],
    name="support-agent",
    repeat=10,                       # agents are random, so run each case several times
)
```

Save a baseline, change something, and run it again:

```bash
agenteval run evals.py --save-baseline
agenteval run evals.py
```

```
task                        baseline  candidate       p  status
refund order 123               10/10       0/10   0.000  regressed
where is order 456 ?            9/10      10/10   1.000  better

Regression: the drop is larger than chance would explain.

Why runs failed:
  refund order 123: WRONG_TOOL (10 of 10 failed runs)
      step 4: called escalate_to_human where passing runs call issue_refund
```

That output comes from [examples/support_agent](https://github.com/sampro14/agentval_system/blob/main/examples/support_agent), which needs no API key.
[examples/live_agent](https://github.com/sampro14/agentval_system/blob/main/examples/live_agent) is the same idea with a real model behind it, from any provider with an
OpenAI-compatible API.

A case passes when all of its checks do: `expected` (the exact output), `check` (a function of the output), `check_steps` (a
function of the steps), `must_call` and `must_not_call` (tool names). `must_call` needs the tool to have
worked at least once, not only to have been tried. Prefer the last two for actions: a model can say "I
have cancelled your order" without cancelling anything.

**Seeing the steps.** If your agent already emits OpenTelemetry spans (the `gen_ai.*` conventions or OpenInference),
AgentEval reads them and you don't need to add anything. Otherwise use `@agenteval.tool` on your tools and call
`agenteval.record_llm(model, input_tokens, output_tokens)` after each LLM reply. Without either you still get pass rates.

**Why a run failed** comes from rules that compare it with passing runs of the same case: `WRONG_TOOL`, `MISSING_TOOL`,
`FORBIDDEN_TOOL`, `CHANGED_RESULT` (a tool gave an answer no passing run got), `BAD_ARGUMENTS`, `TOOL_ERROR`, `LOOP`,
`TIMEOUT`, `MODEL_ERROR`, `AGENT_ERROR`, `NO_OUTPUT`. If the steps look the same as in passing runs, it says `WRONG_ANSWER` rather than guess. Checked with
[faults.py](https://github.com/sampro14/agentval_system/blob/main/examples/live_agent/faults.py): a support agent on a real 4B model was broken in 11 known ways. All 11 were
reported as regressions, 74 of 75 failed runs got a right cause, and an unchanged agent raised no alarm. That is one small
agent, and one rule (`CHANGED_RESULT`) was added because of what this test showed, so expect less on yours.

**When the model provider is down.** Runs refused by the provider (rate limit, quota, outage, bad key) are marked
`PROVIDER_ERROR` and left out, because they say nothing about your agent. If that leaves less than
half of a case's runs, there is no verdict (exit code 2), and such results are never saved as a baseline.

**What is stored.** Full runs, with inputs and outputs, go to `.agenteval/runs/`, which is ignored by git. Baselines hold
only pass/fail, cost, timing, tool names and fingerprints of arguments
and results, so commit `.agenteval/baselines/`. Nothing leaves your
machine unless you set both `AGENTEVAL_URL` and `AGENTEVAL_API_KEY`.

### In GitHub Actions

```yaml
on: pull_request
permissions: { contents: read, pull-requests: write }
jobs:
  agent:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install -r requirements.txt
      - uses: sampro14/agentval_system@v0.1.0
        with: { file: evals.py, max-cost-increase: "0.2" }
        env: { OPENAI_API_KEY: "${{ secrets.OPENAI_API_KEY }}" }
```

It fails the check on a regression and posts the report as a comment. Commit a baseline first; without one the check fails
rather than passing silently.

### For a team: history, production traces and alerts

Run the server ([Quick start](#quick-start)) with `AGENTEVAL_ALLOW_SIGNUP=true`, create a team at `/login`, then make an API
key on the **Team** page.

- **Evaluations:** set `AGENTEVAL_URL` and `AGENTEVAL_API_KEY`, and every `evaluate()` is uploaded and compared with the
  team's baseline.
- **Traces:** point any OpenTelemetry exporter at the server. No AgentEval code needed in the agent:

  ```bash
  export OTEL_EXPORTER_OTLP_ENDPOINT=https://your-server
  export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
  export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20aek_..."
  ```

- **Alerts:** add a Slack webhook on the Team page to hear about regressions.
- **People:** whoever creates the team is its owner. Owners invite people, make keys and change settings; members can see
  everything and choose baselines.

### Hosting it for customers

On a machine with Docker, and a domain pointing at it:

```bash
cp deploy/.env.example deploy/.env      # set DOMAIN, POSTGRES_PASSWORD and the limits
docker compose -f deploy/docker-compose.yml up -d --build
```

That runs the dashboard, API and database behind [Caddy](https://caddyserver.com), which gets the https certificate. The
benchmark endpoints are left out (they have no login and spend LLM money).

| Need | How |
|---|---|
| Limit what teams send | `AGENTEVAL_MONTHLY_SPANS` and `AGENTEVAL_MONTHLY_EVALS`, per calendar month. Over the limit, uploads get a 429. |
| Give one customer more | `docker compose -f deploy/docker-compose.yml exec api uv run --no-sync python -m agenteval.apps.admin limits ann@example.com --spans 500000` |
| See every team's usage | the same command, with `teams` instead of `limits ...` |
| Delete old traces | `AGENTEVAL_TRACE_RETENTION_DAYS`, checked every hour. Evaluations are kept. |
| Forgotten passwords | set `AGENTEVAL_SMTP_HOST` and the user can ask for an email. Otherwise an owner makes a link on the Team page, or you do with `reset-link ann@example.com`. |
| A customer wants out | an owner can delete the team and all its data on the Team page. |
| Back up | `docker compose -f deploy/docker-compose.yml exec postgres pg_dump -U agenteval agenteval > backup.sql` |

Payment isn't built in: charge however you like, then set the customer's limits with the admin command. Login attempts are
limited per API process, so run one, or limit them in front of the server too.

## The built-in benchmark

The rest of this page is about the other half of the project: a benchmark that runs seven agents on real coding tasks and
works out which one caused each failure. You don't need it to test your own agent.

**[▶ Watch recorded runs](https://sampro14.github.io/agentval_system/)** · [Results](#results) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Dashboard](#dashboard) · [Regression testing](#regression-testing) · [Cost monitoring](#cost-monitoring) · [Command-line tools](#command-line-tools) · [Roadmap](#roadmap)

<img src="https://raw.githubusercontent.com/sampro14/agentval_system/main/docs/media/demo.gif" alt="AgentEval dashboard walkthrough: a clean pass with a real diff and sandboxed test run, then a run that fails, gets diagnosed, and repairs itself" width="860" />

Two real runs against the `authkit` benchmark app, driven by Gemini through the live dashboard, not staged or mocked. The second run genuinely failed on its first attempt (an empty draft), was attributed to the `CODE_GENERATION` stage with 95% confidence, and recovered after one repair — exactly the kind of trajectory a single pass/fail number would hide.

| **7 agents** | **Execution is ground truth** | **15/15 caught, 0/9 false alarms** | **Runs offline in CI** |
|:---:|:---:|:---:|:---:|
| planner → researcher → coder → executor → validator → failure analyzer → repairer, with a bounded repair loop | generated code runs in Docker with no network and CPU, memory, process and time limits | on held-out planted bugs and clean controls, 3 runs each; the right agent was blamed in 12 of 15 ([results](#results)) | fake LLM and fake sandbox, so the test suite needs no API key or Docker |

### The problem

Most agent benchmarks report a single number: *"task success rate: 82%."* That number can't tell you why the
other 18% failed. Was the plan wrong? Did the agent read the wrong files? Was the code buggy, the test
environment broken, or did a "fix" break something else? Each cause needs a different remedy.

AgentEval records every run as a full, observable **trajectory**:

```
Plan → Research → Draft → Execute → Validate → Diagnose → Repair → Re-execute → Evaluate
```

- **Every step is stored** as a structured event: output, latency, token usage and cost.
- **Ground truth comes from execution.** Generated code runs in an isolated Docker sandbox, and the pass/fail
  result comes from that run, not from the agent's own claim.
- **Failures are attributed.** Each failure gets a category and the responsible agent, decided by rules first
  and by an LLM only when the rules aren't confident.
- **Nothing is hidden behind one score.** The goal is a multi-dimensional reliability scorecard, not a single
  opaque number.

### What's inside

- **Multi-agent orchestration** — seven agents (planner, researcher, coder, executor, validator, failure
  analyzer, repairer) composed as a stateful graph in [LangGraph](https://github.com/langchain-ai/langgraph),
  with a bounded retry loop instead of an open-ended agent runtime.
- **Evidence over self-report** — every "did it work?" question is answered by something that actually ran
  (compile, pytest, a hidden acceptance test in a sandbox), never by asking the model.
- **A hybrid classifier, not just an LLM wrapper** — failure attribution runs deterministic rules first and
  only calls an LLM when confidence is below a threshold, with every decision tagged by which path produced it.
- **An evaluator that evaluates itself** — a [fault-injection harness](#command-line-tools) plants 16 known
  bugs (plus 6 untouched controls) into reference solutions and scores whether the validator and failure analyzer catch and correctly
  attribute each one, on held-out splits never tuned against ([results](#results)).
- **A full delivery, not a notebook** — FastAPI + Postgres + Redis-backed async workers on the backend, a
  Next.js dashboard on the front end, Alembic migrations, and a pytest suite that runs offline against a fake
  LLM and fake sandbox (no API key or Docker required for CI).

## Results

Held-out split of the fault suite: 5 planted bugs and 3 untouched controls, each run 3 times with Gemini 3.8 Flash
(27 Nov 2026). The evaluator was never tuned on these cases.

| Agent under test | Measure | Result |
|---|---|---|
| Validator | Bug runs caught | **15 / 15** |
| Validator | Clean controls wrongly flagged | **0 / 9** |
| Failure analyzer | Right failure category and right agent blamed | **12 / 15** (rules 6/6, LLM 6/9) |
| Validator | Cost per run | about 1,100 tokens and 4 s |

Raw output, one record per run: [validate](https://github.com/sampro14/agentval_system/blob/main/docs/results/validate-heldout-20261127-150634.json) ·
[analyze](https://github.com/sampro14/agentval_system/blob/main/docs/results/analyze-heldout-20261127-150659.json).

What these numbers don't show:

- **The sample is small.** Five bugs and three controls make this a check, not a benchmark.
- **One blind spot.** All three attribution misses are the same case, `pr-plan-omits-expiry`: the plan left out the
  one-hour reset-token expiry, the code followed the plan, and the LLM blamed the coder instead of the planner.
- **Confidence isn't calibrated.** The analyzer's average confidence was 0.95 when it was wrong and 0.91 when it was
  right, so its scores shouldn't be read as probabilities yet.
- **One model.** These are Gemini 3.8 Flash results; `--provider` runs the same cases on Anthropic, OpenAI or DeepSeek.

```bash
uv run python -m agenteval.dev.faults validate --split heldout --repeat 3
uv run python -m agenteval.dev.faults analyze  --split heldout --repeat 3
```

## How it works

```mermaid
flowchart LR
    S([Start]) --> P[Planner]
    P --> R[Research]
    R --> D[Draft / Coder]
    D --> E[Execute<br/><i>Docker sandbox</i>]
    E --> V{Validate}
    V -- pass --> EV[Evaluate]
    V -- fail --> A[Analyze failure]
    A -- repair budget left --> RP[Repair]
    RP --> E
    A -- budget exhausted --> EV
    EV --> F([End])
```

| Stage | What it does |
|---|---|
| **Planner** | Turns the task into a structured plan and requirements. |
| **Research** | Picks the files from the target codebase worth reading. Scored against a ground-truth list of needed and helpful files. |
| **Draft** | The coder writes the change and its tests. |
| **Execute** | Runs `compile`, then `pytest`, in the sandbox and produces a JUnit report with per-test results. A sandbox failure (for example a missing image) is recorded as evidence, not a crash. |
| **Validate** | Evidence checks, then an LLM review of requirement and test coverage. |
| **Analyze failure** | Attributes the failure to a category and the responsible agent. |
| **Repair** | Re-runs the coder with the failure record as feedback. |
| **Evaluate** | Scores the attempt against hidden acceptance tests and writes the report. |

<details>
<summary><b>Failure categories</b></summary>

`PLANNING` · `RETRIEVAL` · `CONTEXT` · `TOOL_SELECTION` · `TOOL_EXECUTION` · `CODE_GENERATION` · `VALIDATION` · `ENVIRONMENT` · `REPAIR` · `UNKNOWN`

Rules cover sandbox and environment errors, compile errors, missing tests, unavailable dependencies,
regressions after a repair, and requirements missing from the plan or the code.

</details>

### Benchmark tasks

Agents work against a small auth library (`authkit`, in [datasets/sample_app](https://github.com/sampro14/agentval_system/blob/main/datasets/sample_app)). Each task
has hidden acceptance tests and a list of the files an agent should find.

| Task | Difficulty | Focus |
|---|---|---|
| `change-password` | easy | single module, tests required |
| `email-validation` | easy | single module, tests required |
| `login-lockout` | medium | stateful logic, SQL migration |
| `delete-account` | medium | foreign keys |
| `login-form-validation` | medium | browser / Playwright |
| `password-reset` | hard | multi-file, SQL migration, tokens |

## Quick start

**Requirements:** Python 3.12, [uv](https://docs.astral.sh/uv/), Node 20+, and Docker (running).

```bash
git clone https://github.com/sampro14/agentval_system.git
cd agentval_system

uv sync
cp .env.example .env                  # then edit it, see below
docker compose up -d postgres redis   # Postgres on host port 5433 (override with AGENTEVAL_PG_PORT)
docker compose build sandbox          # image that runs generated code
docker compose build sandbox-browser  # optional, ~2GB: only for the login-form task
uv run alembic upgrade head
```

In `.env`, set at least:

```bash
AGENTEVAL_LLM_PROVIDER=gemini         # anthropic | openai | gemini | deepseek | fake
GEMINI_API_KEY=...                    # the key for the provider you chose
AGENTEVAL_ENABLE_DEV_ENDPOINTS=true   # needed for the "One agent at a time" page
```

> **No API key?** Set `AGENTEVAL_LLM_PROVIDER=fake` to exercise the full pipeline offline with canned
> responses. It's useful for seeing the mechanics end to end, but the draft it writes is a fixed stub — point
> it at a real provider to see the agents work on the actual `authkit` tasks.

Then start three processes, each in its own terminal:

```bash
uv run uvicorn agenteval.apps.api.main:app --port 8001   # A: the API
uv run python -m agenteval.workers.run_worker            # B: runs the agents
cd apps/web && npm install && npm run dev                # C: the dashboard
```

Open **http://localhost:3000**, pick a task and a provider, press **Start run**, and watch the steps appear.

<details>
<summary>Notes on ports, the worker, and resetting</summary>

- The API uses port 8001 because 8000 is often taken. If you change it, set `NEXT_PUBLIC_API_URL` for the dashboard.
- The worker runs on the host rather than in Compose because it bind-mounts per-run workspaces into sibling sandbox containers.
- To wipe everything and start over (destroys the local database): `docker compose down -v`, then `rm -rf .agenteval-dev /tmp/agenteval`.

</details>

## Dashboard

| Page | What it shows |
|---|---|
| **Runs** | Start a run with a chosen task and provider, and watch the pipeline advance stage by stage. |
| **Run detail** | The full trajectory as a timeline: each event's output, latency, tokens, failures and repairs. |
| **Regressions** | Compares two suites of runs: pass rates per task, the verdict, failure causes and cost. |
| **Costs** | Spend by agent, model, task and day, and the cost per solved task. |
| **One agent at a time** | Runs a single agent on a task and shows its prompt, raw reply and result. Each agent continues from the previous agent's saved output. |

## Hosted replay

The [replay site](https://sampro14.github.io/agentval_system/) is this dashboard built as static files. It serves runs recorded with real models and the
real sandbox, and plays each one back step by step, so you can watch the agents work without installing anything.
Nothing runs there and no API keys are involved.

To refresh it, start the API and the worker (see [Quick start](#quick-start)), finish a few runs, then:

```bash
uv run python -m agenteval.dev.replay --run <id> --run <id>   # or no --run for every finished run
git add apps/web/public/replay && git commit -m "Refresh the replay" && git push
```

The exporter scrubs home-directory paths and anything shaped like an API key. On a push to `main`, the `replay-site`
workflow builds `apps/web` with `NEXT_PUBLIC_REPLAY=1` and publishes it to GitHub Pages.

## Regression testing

Changed a prompt, a model or an agent? Run the same tasks before and after, then compare:

```bash
uv run python -m agenteval.dev.regression run before --repeat 5 --wait   # spends LLM money: tasks x repeats
# ...make your change and restart the worker...
uv run python -m agenteval.dev.regression run after --repeat 5 --wait
uv run python -m agenteval.dev.regression compare before after --max-cost-increase 0.2
```

A run passes if the task's hidden acceptance test passes. Agents are random, so the verdict comes from an exact
permutation test stratified by task, not from a raw difference in pass rate:

| Verdict | Meaning | Exit code |
|---|---|---|
| `ok` | No task passes less often | 0 |
| `possible_regression` | Some task dropped, but it could be chance; raise `--repeat` | 0, or 1 with `--strict` |
| `regressed` | The drop is larger than chance would explain (5% level) | 1 |
| `no_signal` | No run passed in either suite, so nothing could get worse | 2 |
| `incomplete` | Runs are still going | 2 |

The report also shows which failure categories and agents changed, and the change in cost. With 3 repeats, only a task
that goes from 3/3 to 0/3 can count as a regression on its own, so use 5 or more when it matters.

## Cost monitoring

Each LLM call is priced when it is made, using the model that answered, the prompt size and the time of day where
the vendor's price depends on them. The **Costs** page and `GET /api/v1/costs` break spend down by agent, model, task
and day, and show the cost per *solved* task, which includes what failed runs cost.

Costs are estimates at list price ([pricing.py](https://github.com/sampro14/agentval_system/blob/main/agenteval/llm/pricing.py), checked 30 Dec 2026). They leave out
cached-input discounts, and calls that failed or timed out. A model with no known price is reported as unknown, not as
free; set `AGENTEVAL_PRICES='{"my-model": [1.0, 5.0]}'` (USD per million input and output tokens) to price it. Runs
that finished before costs were tracked also show as unknown.

## Command-line tools

```bash
# Run one agent on one task, and print everything it did
uv run python -m agenteval.dev.stage planner --task password-reset
uv run python -m agenteval.dev.stage research --task password-reset   # continues from the planner's saved state
uv run python -m agenteval.dev.stage planner --task all --brief       # every task, compact table

# Score the failure-handling agents against known-broken solutions
uv run python -m agenteval.dev.faults validate                        # dev split (safe to tune on)
uv run python -m agenteval.dev.faults validate --split heldout        # only for the final check
uv run python -m agenteval.dev.faults validate --case da-no-tests --repeat 3
```

The fault suite has 22 cases: 16 deliberate single faults (a missing migration, a plaintext token, a wrong
lockout threshold, a syntax error, an infinite loop, and so on) and 6 untouched controls. The planner, research
and coder LLM calls are skipped, and the real executor runs in the real sandbox.

## Reference

<details>
<summary><b>API reference</b></summary>

Base path `/api/v1`.

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/runs` | Create a run (`202 Accepted`) |
| `GET` | `/runs` | List runs |
| `GET` | `/runs/{id}` | Get a run |
| `GET` | `/runs/{id}/trajectory` | Every event in the run |
| `GET` | `/runs/{id}/failures` | Attributed failures |
| `GET` | `/runs/{id}/evaluation` | Evaluation results |
| `POST` | `/suites` | Queue a named suite: tasks x repeats |
| `GET` | `/suites` | List suites |
| `GET` | `/suites/compare?baseline=&candidate=` | Regression report |
| `GET` | `/costs?days=30` | Spend breakdown |
| `POST` | `/evals` | Upload an evaluation (API key) |
| `GET` | `/evals`, `/evals/{id}` | Evaluation history (login) |
| `POST` | `/v1/traces` (no `/api/v1`) | OTLP/HTTP trace ingestion (API key) |
| `GET` | `/traces`, `/traces/{id}` | Traces (login) |
| `GET` | `/tasks` | Available benchmark tasks |
| `GET` | `/providers` | Configured LLM providers |

```bash
curl -X POST localhost:8001/api/v1/runs -H 'content-type: application/json' \
  -d '{"task_id": "change-password", "provider": "gemini"}'
curl localhost:8001/api/v1/runs/<id>/trajectory
```

</details>

<details>
<summary><b>Project structure</b></summary>

```
agenteval/
├── sdk/             what agent teams install: evaluate(), tool recording, the agenteval command
├── agents/          planner, researcher, coder, executor, validator, failure_analyzer, repairer
├── orchestration/   LangGraph workflow, shared state, repair policy
├── execution/       Docker sandbox, workspaces, compile/pytest checks, JUnit reports
├── evaluation/      retrieval, draft and acceptance scoring, run report, regression and cost reports
├── llm/             provider layer (Anthropic, OpenAI, Gemini, DeepSeek, fake) and prices
├── observability/   trajectory events and tracing
├── storage/         SQLAlchemy models, repositories, Alembic migrations (Postgres)
├── workers/         Redis-backed run worker
├── apps/api/        FastAPI app and routes
└── dev/             single-agent stage runner, fault-injection harness and regression command
apps/web/            Next.js dashboard
datasets/            sample app, tasks, reference solutions, acceptance tests, fault cases
docs/                system design and learning guide
tests/               pytest suite
```

</details>

<details>
<summary><b>Development and tests</b></summary>

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agenteval
uv run pytest
```

The tests use SQLite and scripted fake LLM and sandbox classes, so they need no API key. The Docker
integration tests run only when the matching sandbox images are built. CI builds the base image but not the
browser image.

</details>

## Roadmap

- [x] **1. Core runtime**: FastAPI, LangGraph workflow, Docker sandbox, Postgres storage, Redis worker, LLM providers
- [x] **2. Validation**: pytest and Playwright execution, validator agent, failure analyzer
- [x] **5. UI** (partial): Next.js dashboard with run and trajectory viewers
- [x] **9. Any agent**: SDK, GitHub Action, OpenTelemetry traces, team accounts and alerts
- [x] **8. Operations**: regression testing between suites, cost monitoring
- [ ] **3. Evaluation**: stage-level metrics engine, reliability scorecard, OpenTelemetry tracing
- [ ] **4. Recovery**: targeted repair agent, retry policy, recovery metrics
- [ ] **6. Research**: benchmark dataset, baselines, ablation studies
- [ ] **7. Attribution**: tell planning faults from code faults (the held-out miss) and calibrate confidence

## License

Released under the [MIT License](https://github.com/sampro14/agentval_system/blob/main/LICENSE).
