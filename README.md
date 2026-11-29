# agent-workflow-orchestrator

Run coding agents in isolated Git worktrees, and let plain code, not a model, decide what passes.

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

## Swarm: a research question worked in layers

```bash
team swarm examples/swarm/ring_question.md \
  --layers 1,3,9 \
  --models claude:LEAD_MODEL codex:SUBLEAD_MODEL claude:WORKER_A,codex:WORKER_B \
  --check "energy=python3 examples/swarm/check_ring_energy.py {final}"
```

`--layers` is the whole shape: `1,3,9` is one lead, three sub-leads and nine workers. `1` is a
single agent, the baseline every larger shape has to beat. Add `--dry-run` to see the tree and
the number of model calls before spending anything.

How a run goes:

1. **Plan, top down.** Each agent with a team splits its task into one sub-task per member.
2. **Work.** The bottom layer answers, in parallel.
3. **Synthesise, bottom up.** Each agent with a team reads the reports, which it is told may be
   wrong or disagree, and answers its own task. The lead ends with a `FINAL ANSWER:` line.
4. **Check.** Your `--check` commands decide whether the answer is right: exit 0 is PASS, 1 is
   FAIL, anything else is UNKNOWN. `{final}` is the path of a file holding the final-answer
   line and `{answer}` the lead's full answer. No model ever marks a run correct.

`--models` takes one entry per layer, lead first; the last entry covers the layers below it.
A comma rotates models inside each team, so `claude:A,codex:B` gives every team both.

Things to know before scaling up:

- **Calls, not agents, cost money.** An agent with a team is called twice. `1,3,9` is 13 agents
  and 17 calls; `1,10,100` is 111 agents and 122 calls. A run that needs more than `--max-calls`
  (default 40) refuses to start.
- **`--parallel`** caps model calls in flight (default 3). Subscription CLIs rate-limit quickly;
  large shapes need the API providers.
- **Without `--code`, swarm agents have no tools.** They reason; they cannot compute. In the one
  live trial so far (see below) that was the binding limit, not the number of agents.
- A failed member is reported to its lead as failed. A plan that does not come back as the
  right number of sub-tasks falls back to giving each member the whole task, and says so in
  the log.

The exit code is 0 when every check passes, 1 when a check fails or is unknown, and 3 when the
run was stopped or the lead failed. Each run directory holds `question.md`, `answer.md`,
`final.txt` and `events.jsonl`.

### Letting agents run code

```bash
team swarm QUESTION --layers 1,3 --models claude:MODEL --code
```

With `--code`, an agent that wants a computation writes Python in a fenced block starting
```` ```python run ````. The orchestrator runs it and shows the agent what it printed, up to
`--code-rounds` times per answer (default 2). Planners do not run code; workers and leads do.
Because the loop is in the orchestrator, it works the same for every provider.

Code a model wrote is untrusted, so each run gets:

- a fresh, empty scratch directory, a scrubbed environment and `python -I`
- a wall-clock and CPU limit (`--code-timeout`, default 60 s), an output cap and a file-size cap
- on macOS, the system sandbox: no network, no writing outside the scratch directory, no reading
  of `~/.ssh`, `~/.aws`, `~/.claude`, `~/.codex`, keychains and similar

Only macOS has the sandbox layer. Elsewhere `--code` refuses to start unless you pass
`--allow-unsandboxed-code`, which leaves only the limits. Agents are told which of numpy, scipy,
sympy, mpmath and networkx the interpreter can import; use `--python PATH` to pick an
interpreter that has them.

Each code round is another model call, so the call counts above become upper bounds:
`1,3` with two rounds is up to 13 calls.

## Bench: accuracy and cost per shape

```bash
pip install -e '.[bench]'                         # numpy, for the exact answers
team bench generate questions.json --count 20 --sizes 4-10 --seed 1
team bench run questions.json --shape 1 --shape 1,3 --shape 1,3,9 \
  --models claude:LEAD claude:SUB claude:WORKER,codex:WORKER \
  --code --out results/ --dry-run                 # drop --dry-run to run it
team bench report results/
```

`generate` draws spin-1/2 chain Hamiltonians (ring or open, XXZ anisotropy, optional
next-nearest coupling) and asks for a ground-state energy, a gap, the lowest energy in a spin
sector, or a degeneracy. The exact answers come from diagonalisation and are stored in the
file, which no agent is shown. A new seed gives new questions, so nothing can have been
memorised, and chain length is the difficulty dial.

`run` puts every question to every shape and scores the number in each FINAL ANSWER line
against the exact value. No model judges anything. Agents are told that line must hold one
number; a line holding several different numbers is reported as no answer, not guessed at. It refuses to start past `--max-calls`
(default 150) for the whole benchmark, writes one row per run to `results.jsonl`, and skips rows
that are already there, so an interrupted benchmark resumes where it stopped. Run it once with
`--code` and once without, into the same `--out`, to compare the two.

`report` gives accuracy, wrong answers, non-answers, calls, cost and time per shape, and warns
when there are too few questions for a difference between rows to mean anything.

### What the first live trial showed (29 November 2026)

The example question asks for the ground-state energy of the 6-site Heisenberg ring; the check
computes the exact value, -2.802776 J, and compares.

| Shape | Models | Result | Check |
|---|---|---|---|
| `1,3` (5 calls) | Sonnet lead, Haiku workers | The three workers reported -1.5, -2.6667 and -2.1850. The lead noticed they disagreed, said it would verify by running code, could not, and gave no final answer. Cost $0.53. | UNKNOWN |
| `1` (1 call) | Sonnet | Thought for the full 10-minute limit and timed out with no answer. Cost not reported. | not run |
| `1` with `--code` (2 calls) | Sonnet | Wrote a 64x64 exact diagonalisation, ran it in the macOS sandbox, and reported -2.8028. About 10 seconds, $0.03. | PASS |

Three runs are an anecdote, not a rate, and they were not run under matched conditions. What
they do show: the orchestration worked (planning, parallel work, a lead that refused to trust
conflicting reports, a check that refused to pass), and on a question that needs a real
computation, one agent that could run code got there where one agent and four agents without it
did not.

The passing run also shows what a check does and does not certify. Beside the correct number the
agent offered a closed form, -(1 + sqrt 13)/2, which is -2.3028 and wrong; the correct form is
-(2 + sqrt 13)/2. The check compared the number and nothing else, so the prose around a PASS is
still unverified.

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
| `team swarm` | Research mode: agents in layers work one question, scored by your checks. |
| `team bench` | Generate questions with exact answers, run them at several shapes, report accuracy and cost. |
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
| `swarm.py` | The layered plan, work, synthesise and check cycle. |
| `coderun.py` | Runs agent-written Python under limits, inside the macOS sandbox where there is one. |
| `bench.py` | Question generator with exact answers, the benchmark runner and its report. |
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
