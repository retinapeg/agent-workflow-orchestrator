# agent-workflow-orchestrator

Run coding agents in isolated Git worktrees, and let plain code, not a model, decide what passes.

> **Assistants helping with this repository: read [HANDOFF.md](HANDOFF.md) first.** It holds the
> current state, what is decided, and the one next step.

Claude Code and Codex each build the same task in their own worktree cut from one frozen commit.
They review each other's diffs. Deterministic checks run in a fresh checkout of every candidate, and
scoring reads only those check results. A model's review can reject a candidate but can never rescue
one that fails a required check.

**Status: mid-rebuild (0.4.0).** What works today: `team swarm` (research agents in layers,
optionally running code, scored by your own checks), `team bench` (accuracy and cost per swarm
shape), `team watch` (a live local page for any run) and the two build modes, `team hack` and
`team dev`. See [Roadmap](#roadmap) for what is next.

## Install

```bash
pip install -e '.[dev]'
pytest -q
```

Python 3.11 or newer. The suite runs offline with scripted providers: no credentials and no model
calls.

## Try it without credentials

```bash
python examples/offline/run_demo.py
```

This creates a throwaway repository, runs two scripted agents through a full build, review and
check cycle, and prints the report and the audit directory.

## Start from the page, no commands

```bash
team app --install     # once, on macOS: adds a Team icon to ~/Applications
```

After that, open **Team** from Spotlight like any other application; no terminal is needed.
`team app` opens the same window from a terminal, and `team watch` opens it as a browser tab.
The window is Chrome showing a page served by this machine to this machine only.

In the window: Press **New run**, type the question or task, pick the kind of run
(research swarm, ask several models, or build in a repository), set the shape and the models,
and press **Start**. The page shows how many agents and model calls the shape means before you
start, then follows the run live, with a stop button. It starts the same commands described
below; nothing is available there that the command line lacks.

The page listens on `127.0.0.1` only and refuses requests that do not come from itself.

## Ask several agents the same question

```bash
team ask "Is the ground state of the 6-site Heisenberg ring unique?" \
  --agent claude:MODEL --agent codex:MODEL
```

Each `--agent` is `provider:model`. Every agent's answer prints as it arrives, labelled with the
agent's id, and the whole run is written to one `events.jsonl`.

| Provider | Runs on | Needs |
|---|---|---|
| `claude` | Claude Code CLI | your Claude sign-in |
| `codex` | Codex CLI | your ChatGPT sign-in |
| `anthropic` | Anthropic API, billed per token | `ANTHROPIC_API_KEY` and `pip install -e '.[api]'` |
| `openai` | OpenAI API, billed per token | `OPENAI_API_KEY` and `pip install -e '.[api]'` |
| `scripted` | nothing; replays fixed text | nothing (write it as `--agent scripted`) |

Useful options: `--parallel N` (agents running at once, default 3), `--system TEXT`, `--effort`,
`--timeout SECONDS`, `--pricing FILE`, `--json`.

**Cost.** The Claude Code CLI reports its own cost. For everything else the tool estimates
what the run would have cost on the API, from token counts and list prices, and marks it
`≈$0.0123 at API prices`. A subscription run has no marginal cost; the estimate is there so runs
can be compared.

- The prices ship in `src/agent_arena/prices.toml`, each with its source and the date it was
  read. Copy it to `~/.agent-arena/pricing.toml`, or pass `--pricing`, to change or add models.
- `codex:default` lets Codex pick its model. If its output does not name the model, the call is
  priced as the table's assumed model and the figure says so
  (`model not reported; priced as gpt-6.2-sol`). Pin it, for example `codex:gpt-6.2-astra`, to
  remove the assumption.
- A model with no price, or a call with a missing token count, is shown as cost unknown, never
  as zero.

### The event log

Every model call in this project goes through `run_agent` in `agents.py`, and everything an agent
does is appended to the run's `events.jsonl`, one JSON object per line:

| `kind` | Carries |
|---|---|
| `run_started`, `run_finished` | run-level settings and outcome |
| `agent_started` | provider, model, parent agent, and the system text and task as sent |
| `text` | a chunk of the agent's answer, in arrival order |
| `tool` | a tool the agent used |
| `error` | what went wrong inside the agent |
| `agent_finished` | ok, final text, per-call token usage, cost, duration |

`seq` increases by one per event across the run, so a viewer can resume from the last number it saw.

## Use it on a real repository

Copy `team.example.toml` to `team.toml`, set the checks for your project, then:

```bash
team doctor --config team.toml                      # are the agent CLIs installed and signed in?
team hack "Add a /health endpoint" --repo . --config team.toml
team dev  task.md --repo . --config team.toml
```

| Command | What it does |
|---|---|
| `team ask` | Send one question to several agents at once and watch them answer. |
| `team build` | Keep an agent working in a repository until your checks pass. `--builders N` runs N attempts at once, each on its own branch, and keeps the one that passes in the fewest rounds. |
| `team queue` | Run several builds one after another, for unattended work. |
| `team swarm` | Research mode: agents in layers work one question, scored by your checks. |
| `team bench` | Generate questions with exact answers, run them at several shapes, report accuracy and cost. `--retries K` adds the matched-budget baseline: K independent single agents and a plurality vote. |
| `team app` | The page in its own window. `--install` adds a Team icon so no terminal is needed. |
| `team watch` | The same page as a browser tab: start runs, watch them live, stop them. |
| `team hack` | Fast mode. One revision round and a 5-minute limit per agent phase by default. |
| `team dev` | Careful mode. Two revision rounds and a 10-minute limit per agent phase by default. |
| `team doctor` | Validate the configuration and that each provider is available. |
| `team status` | State of the latest run. |
| `team results` | Report for the latest run. |
| `team open winner\|report` | Open the winning patch or the report. |
| `team verify RUN` | Verify the SHA-256 manifest of a run's audit directory. |
| `team integrate RUN` | Create a new branch and worktree holding exactly the winning tree. |

Both modes run the same checks and the same cross-provider review; they differ in how long and how
many rounds the agents get. Nothing is ever pushed, and your checked-out branch is never written to. `team integrate` creates a
new branch for you to inspect and merge yourself.

## What is in the box

| Module | Job |
|---|---|
| `process.py` | Run a subprocess in its own process group with timeouts, output caps and clean termination. |
| `gitops.py` | Private clone, one worktree per agent, a fresh detached worktree per check. |
| `providers/` | Adapters for Claude Code CLI, Codex CLI, the Anthropic API and the OpenAI API, plus a scripted provider for tests. |
| `evaluator.py`, `scoring.py` | Run the configured checks and benchmarks; pick the winner from those results alone. |
| `orchestrator.py` | The build, review, revise and evaluate cycle. |
| `audit.py` | An append-only `events.jsonl` and a hashed manifest for every run. |
| `agents.py` | The one model-call boundary: `run_agent` and `run_agents`, streaming into the event log. |
| `events.py` | The append-only event log every run writes and every viewer reads. |
| `swarm.py` | The layered plan, work, synthesise and check cycle. |
| `coderun.py` | Runs agent-written Python under limits, inside the macOS sandbox where there is one. |
| `bench.py` | Question generators with exact answers, the benchmark runner and its report. |
| `build.py` | The keep-going loop (`team build`) and the job queue (`team queue`). |
| `runs.py`, `watch.py`, `watch.html` | Run directories, the stop signal, and the local watch page. |
| `streams.py`, `pricing.py` | Turn each CLI's event stream into per-call token usage, and price it from a table you supply. |
| `integration.py` | Materialise a winner into a new branch. |

More detail: [reference](docs/REFERENCE.md), [audit format](docs/AUDIT_FORMAT.md),
[provider limits](docs/PROVIDER_LIMITS.md).

## Roadmap

1. **Done: clear the ground.** One command, one package name, the core only.
2. **Done: one model boundary.** `run_agent` streams every agent's prompt, output and cost into
   one event log. Checked live with Claude Code; Codex and the two APIs are tested against recorded
   streams and still need a live run.
3. **Done: `team watch`.** A local page that shows the agent tree live, with each agent's
   output, the running cost and a stop button. The controls for layers and agent counts arrive
   with swarm mode.
4. **Done: `team swarm`.** Research mode: agents arranged in configurable layers (for example
   `1,3,9`), mixing Claude and GPT models, scored by deterministic checks.
   - Done: `--code` (agents run Python under limits, sandboxed on macOS) and `team bench`
     (generated questions, exact scoring, accuracy and cost per shape).
   - `--code` has now run live once (one Claude agent, macOS sandbox). Not yet run against
     live models: `team bench`, a swarm with `--code`, and the Codex provider.
5. **Partly done: the keep-going loop.** `team build` and `team queue` run on the new boundary.
   Done: starting and dialling runs from the watch page.
   Still to do: fold `hack` and `dev` into it as presets, swarm as a switch inside a build,
   and Gemini as a provider.

## Earlier work

Until 0.3.2 this repository also held Autobuild (a phone-operated control plane with its own web
app), a single-agent run mode with a cost ledger, adaptive multi-task loops and a synthetic campaign
demo. All of it, including the recorded live-run evidence, is preserved at the
[`archive/autobuild-v0.3.2`](../../tree/archive/autobuild-v0.3.2) branch. The earlier validation log is in
[docs/VALIDATION.md](docs/VALIDATION.md).

The one recorded live Codex-versus-Claude contest is what motivated the controlled experiment in
[agent_reliability_lab](https://github.com/retinapeg/agent_reliability_lab): Codex's review caught a
Unicode lowercasing bug in Claude's first implementation, and Claude fixed it in revision. That is
one observation, not a rate.

## License

MIT
