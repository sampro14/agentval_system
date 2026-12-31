# Pull request demo

A small customer-support agent that AgentEval tests on every pull request that touches this folder. Two
[open pull requests](https://github.com/sampro14/agentval_system/pulls) show it working:

| Pull request | What it changes | AgentEval check |
|---|---|---|
| Demo: be more careful with refunds | one line of the prompt, which stops the agent giving refunds | ❌ fails on purpose, and says why |
| Demo: thank the customer | one line of the prompt, which is harmless | ✅ passes |

Both look fine in review. Only running the agent shows that the first one breaks it.

## Try it yourself

```bash
pip install agenteval-ci
git clone https://github.com/sampro14/agentval_system.git
cd agentval_system/examples/pull_request_demo

agenteval run evals.py
```

That compares the agent with the saved baseline and finds no regression. Now replace the refund line in `prompt.txt` with
`- Be careful with refunds. Pass refund requests to a colleague.` and run it again.

No API key is needed: the "model" is a small script that follows a few phrases in the prompt and sometimes makes a
mistake, as a real model would. Everything else is what you'd use with a real one.

## What's here

| File | What it is |
|---|---|
| [prompt.txt](prompt.txt) | the agent's instructions |
| [agent.py](agent.py) | the agent: a loop, three tools and the stand-in model |
| [evals.py](evals.py) | what the agent must get right |
| [.agenteval/baselines/](.agenteval/baselines) | results from the version on `main`, to compare with |
| [demo.yml](../../.github/workflows/demo.yml) | the workflow that runs the check |

To test your own agent, follow [the guide](../../README.md#test-your-own-agent).
