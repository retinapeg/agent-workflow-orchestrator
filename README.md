# agent-workflow-orchestrator

Run coding agents in isolated Git worktrees, and let plain code, not a model, decide what passes.

Claude Code and Codex each build the same task in their own worktree cut from one frozen commit.
They review each other's diffs. Deterministic checks run in a fresh checkout of every candidate, and
scoring reads only those check results. A model's review can reject a candidate but can never rescue
one that fails a required check.

**Status: mid-rebuild (0.4.0).** Two build modes work today, and `team ask` runs Claude and GPT
agents side by side through one streaming boundary. The swarm research mode and the live web view
are not built yet; see [Roadmap](#roadmap).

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

Cost is reported by the Claude Code CLI itself. For the other providers it is computed from a
pricing table you supply (see `pricing.example.toml`); without one the cost is shown as unknown,
never as zero.

### Watch a run

```bash
team watch            # the latest run
team watch RUN_DIR    # a specific one
```

Opens a local page showing the agents as a tree (who asked whom), each agent's state, time and
cost, and the selected agent's prompt and output as it streams. **Stop run** cancels every agent
in that run. The page follows whichever agent is active until you click one.

The server listens on this machine only (127.0.0.1) and only reads the run directories. A run
does not need the page to be open, and the page can be opened on a run that has already finished.
From another terminal, `touch RUN_DIR/STOP` does the same as the button; so does Ctrl-C in the
terminal running the agents.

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
| `team watch` | Open a local page that shows a run live, with a stop button. |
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
4. **`team swarm`.** Research mode: agents arranged in configurable layers (for example `[1, 3, 9]`),
   mixing Claude and GPT models, scored by deterministic checks.
5. **Move `hack` and `dev` onto the new boundary.**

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
