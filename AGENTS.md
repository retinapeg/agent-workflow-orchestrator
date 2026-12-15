# Working on Agent Workflow Orchestrator

The standing instructions for anyone, or any agent, working in this repository: Claude Code,
Codex, or a person. They hold whatever the task is. Where the work stands today is in
[HANDOFF.md](HANDOFF.md); what Leo asked for and how far each thing has got is in
[docs/MATRIX.md](docs/MATRIX.md). If something here is wrong, change it in the same commit as
the code that makes it wrong.

## Start here

1. Check `git status --short --branch` and `git rev-parse --short=8 HEAD`.
   The GitHub desktop snapshot is `publish/one-desktop-app`. The original development
   checkout is `feat/one-desktop-app`. They have different histories. Keep the current
   checkout intact. The snapshot excludes private history.
2. Read the top of [HANDOFF.md](HANDOFF.md) for scope and the last verified code.
   [Usability findings](docs/USABILITY.md) are proposed work. A request to inspect or
   publish the project does not authorise implementing them.
3. Start verification offline. Use `env -u TEAM_LIVE .venv/bin/python -m pytest -q` to
   exclude inherited live-test settings. Keep provider probes and live tests opt-in.

## What this is

One macOS application and the `team` command behind it. They put Claude Code and Codex agents
to work together, on a question or on a Git repository, as a workflow of steps with gates.
Plain code, never a model, decides what passed. Python 3.11+, no runtime dependencies; the
screen is plain ES modules served by a local server.

## Rules

1. One checkout (`~/Projects/agent-workflow-orchestrator`, with its own `.venv`), one branch at
   a time. No worktrees of your own, no background jobs, nothing outside this repository.
2. Never push, merge into `main`, force-push, rewrite history or delete a branch without Leo
   saying so in that conversation.
3. Do the task that was asked. One next step at a time, with a stopping condition.
4. Never show a model or a capability that has not been verified, and never call something
   done that has not been run for real. A test with stand-in agents shows the engine's logic;
   only a run with the real tools shows the product. Say which you have.
5. Nothing from Leo's real projects or `~/.team/runs` goes into anything published.
6. The application's interface is the stage (`src/agent_arena/stage/`). Its look is settled.
   Every control on it calls the real engine or is not drawn. Keep the menu's "What does not
   work yet" true.

## Before a change is called done

    .venv/bin/ruff check src tests design
    .venv/bin/ruff format --check src tests design
    MYPYPATH=src .venv/bin/mypy --config-file pyproject.toml src/agent_arena
    node --test tests/js
    .venv/bin/python -m pytest -q

When a capability is claimed, add a test to `tests/test_live.py` and run it. These call the
real Claude Code and Codex on the signed-in accounts and consume allowance. Respect the
user's current limits on provider calls and charges.

    TEAM_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q

Exercise the Stage composer, resume and supervision without provider calls using
`.venv/bin/python tools/stagecheck/workflows.py`. This uses temporary stand-ins.

The application runs the checkout it was installed from. After a Python change, check for
active runs before quitting and reopening it. After a change under `stage/`, Cmd-R is enough.
When native automation is unavailable, `tools/stagecheck/` exercises the page separately.
Distinguish those results from operating the installed window.

## What the engine holds itself to

Each of these was learned from a run that went wrong, or from a review that showed how one
could. `flow.py` and `handoffs.py` say more where they do it.

- **Looking at a file is not waiting for it.** A part of shared-out work that reads what
  another part writes starts from the file as it was, unless it depends on that part. Only
  `depends_on` orders work. The plan is checked for this before any builder is started, and
  nothing guesses the order: it is said, and the planner is asked once.
- **Work is released on a recorded result.** A part that depends on another starts when that
  part has passed its gates, from that part's commit, and the commit is written down. Never on
  a message saying it is ready.
- **A pass belongs to the version it judged.** If the work changes after a gate passed and
  does not go back through it, that pass is stale and the run is not called passed.
- **A verdict that cannot be read is not a pass.** Nor is a gate that never ran, nor a
  workflow with no gate.
- **Keep the check on the whole.** Parts that each pass can still disagree. The check after
  the merge is what stands between a stale read and delivery; no warning replaces it.
- **One process works a run.** It takes a lock; a second is refused. A step cut short is done
  again from the last commit, and work already committed is not asked for twice.
- **Whoever judges should not have built it.** Every model that changed the work counts, not
  only the last. A review by the builder's own provider is said to be a second look.
- **Find what is missing before spending.** A workflow that names a tool this machine lacks
  is refused at the start, not at the step that needs it.
- **Every loop ends, and every run has limits**: minutes, agent calls, loop cycles, spend.
- **Account before dispatch.** Nested calls and retries share the parent budget. Persist
  each claim before calling a provider. Under a USD limit, an uncertain charge stops work
  across restarts. Model discovery must never launch probes on its own.
- **Respect a stop.** Only supervised workflows may replace an unexpectedly lost worker.
  Preserve the deadline, run lock and owner checks. A quota pause requires explicit resume.

## Where things are

| | |
|---|---|
| `agents.py` | The one place a model is called. |
| `workflow.py`, `flow.py`, `handoffs.py` | A workflow as written and checked; the engine that runs it; what parts of shared-out work need from each other. |
| `workflows/` | The workflows that come with the tool. |
| `workflows.py`, `recipe.py`, `stage/composer.mjs` | Validated templates, model roles and the Stage editor. |
| `detached.py`, `awake.py` | Overnight worker supervision and macOS idle-sleep prevention. |
| `context.py`, `context_mcp.py` | Selective shared records, transfer, measurement and MCP tools. |
| `registry.py`, `version.py` | Listed models, explicit checks and server identity. |
| `ask.py`, `swarm.py`, `build.py` | The three older ways of working, still in use. |
| `events.py`, `runs.py`, `history.py` | The event log every run writes, run folders, and a summary of each run. |
| `watch.py`, `launch.py`, `jobs.py`, `stage/` | The local server, starting runs from it, the queue, and the screen. |
| `tests/test_flow.py`, `tests/test_handoffs.py`, `tests/test_live.py` | The engine with stand-in agents; the dependency cases; the real tools. |
