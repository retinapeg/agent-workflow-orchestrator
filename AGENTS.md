# Working on Agent Workflow Orchestrator

Standing instructions for any engineer or coding agent working in this repository. Current scope and
verification evidence live in [HANDOFF.md](HANDOFF.md); per-requirement status lives in
[docs/MATRIX.md](docs/MATRIX.md); [docs/USABILITY.md](docs/USABILITY.md) preserves the historical
six-journey usability audit. Update documentation and matrix rows in the same commit as code changes.

## Checkout and branches

Use `~/Projects/agent-workflow-orchestrator` and its `.venv/bin/team` for development and
launch. Check `git rev-parse --show-toplevel HEAD`, `git status --short --branch -uall` and
`git worktree list` before editing. Preserve outstanding work and read [HANDOFF.md](HANDOFF.md).
The [audit](docs/AUDIT.md) describes an earlier revision.

The release target is one maintained branch, `main`, and one installed Mac application.
During consolidation, finish fixes on the existing `testing` branch, run all gates on the
exact candidate, and fast-forward `main` only after verification. Preserve local work,
drafts and run history. Verify the installed app and the remote SHA before retiring
fully merged and unused `testing` and `staging` refs. Once retired, do not recreate them.
Use temporary isolated worktrees for simultaneous changes and reverify after integration.
Do not create or push permanent feature branches without explicit permission. Temporary
isolated local worktrees are permitted. Keep them local, coordinate one writer per checkout
and retire them only after preserving work and checking for active processes.

## Rules

1. Before switching branches, check for active runs, queued work and other writers. The
   launcher follows this checkout. Restart after a Python change and match the Stage header
   and `/api/version` to Git HEAD. Never publish private development or recovery history.
2. Obtain explicit permission before pushing, promoting, deleting branches, rewriting history
   or force-pushing. Keep probes and live-provider tests opt-in. Run offline verification first.
3. Never display an unverified model or capability, and never mark a matrix requirement `done` from
   stand-in tests alone. Distinguish engine stand-ins, headless browser checks, native window checks
   and real-provider runs. Stage drives Claude Code and Codex; do not claim Gemini runtime support.
4. Exclude real project paths, run identifiers and private transcripts from tracked files.
5. Stage (`src/agent_arena/stage/`) is the single interface (`watch.html` is retired; `/classic`
   serves Stage under the same `script-src 'self'` policy). Every control calls a real backend route,
   and `NOT_ON_STAGE` ("What does not work yet") must stay accurate.

## Verification gates

Run all gates before calling a change done:

```bash
.venv/bin/ruff check src tests design
.venv/bin/ruff format --check src tests design
MYPYPATH=src .venv/bin/mypy --config-file pyproject.toml src/agent_arena
node --test tests/js
node --test tests/js/*.test.mjs
env -u TEAM_LIVE .venv/bin/python -m pytest -q
env -u TEAM_LIVE .venv/bin/python tools/stagecheck/workflows.py
env -u TEAM_LIVE .venv/bin/python tools/stagecheck/engineering.py
```

`node --test tests/js/*.test.mjs` cross-checks directory discovery across Node 24+ releases.
Opt-in real-provider coverage (consumes signed-in Claude Code and Codex allowance; respect user limits):

```bash
TEAM_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q
```

## Core invariants

- **Resolve intent locally with zero provider calls.** Previews for conversation, creation, graph
  modification, engineering and diagnostics never probe or call a model (`intent.py`). Ambiguous
  requests ask one focused question before mutating a draft; explanation follow-ups on a run answer
  from recorded evidence without opening a new build draft. With a project selected, a message that
  is neither clearly a question nor clearly work asks whether to change the project or just answer
  (`project_intent.action` returns `""`). It never silently becomes a read-only answer.
- **Separate reusable role guidance from task objectives.** `node.role` carries reusable structural
  guidance; saved `instructions` carrying a conflicting task block preview and launch in both Stage
  and `launch.py`/`flow.py` (with explicit `Retain`, `Edit` or `Remove` for ambiguous instructions).
- **Only the request makes a run overnight.** `project_intent.overnight` reads it from the words,
  and the plan shows the hours and calls before approval. A feature for the night is ordinary work.
- **Overnight, a failure gets two tries and never holds up the rest.** `night.py` decides. A try
  without progress is undone by a new commit, the other tool gets one, and then the failure is
  set aside until the code changes. A failing check never passes. A settled objection counts as
  progress, at most five times per run. An answer that does not come is asked for again, at most
  five rounds, and never counts as a pass. Fewer loop cycles than calls are his own cap, and it
  holds. The last message says what works and what is left, for the newest version whose earlier
  failures now pass, even if the run ended before its review.
- **Overnight, wait for a tool that takes no calls.** `allowance.py` reads the refusal and its reset
  time. The run keeps its place and a builder's unfinished files, shows the next try and makes the
  same call again. Small calls count as calls. A refusal is a failed try only right after a small
  call that passed, and only for a step that the other tool can take over. If the tool comes back
  too late for this run, only the part that needs it stops. Never switch to a key, another account
  or the other tool for this. By day a usage limit still ends the run.
- **Overnight, begin a step only with enough power.** `power.py` reads `pmset`. On battery a new
  run waits for the charger, unless he chose to start without it. At 20 percent an overnight run
  waits after its current step, unless he started it on a battery that low. That wait stops the
  clock of the run and its supervisor.
- **Overnight, go on after a restart, once and by itself.** A supervisor holds a lock and leaves a
  sign of life (`alive.json`). When Stage opens, `detached.py:carry_on` takes over a run whose
  supervisor vanished, at most three times per run. A restart ends programs with a signal, which
  is not his stop. What that signal ends has not failed and is done again (`flow.py:_going_down`).
  His Stop and Pause always hold. Time while the Mac was off does not count. The worker ends at
  its own time limit, and the supervisor steps in 30 seconds later.
- **Bind launch to the exact proposal revision.** `/api/propose`, `/api/workflows/prepare`,
  `/api/flow/check`, `/api/start` and `/api/queue` bind `revision` and `repo_head` across task, graph,
  roles, checks, protected paths and limits. Queue execution, resume and live edits re-verify conflicts.
- **Protect pending limits.** `Validate` and outside clicks commit valid pending `Limits` edits
  atomically or block visibly without discarding user input.
- **Freeze independent research before peer challenge.** In `protocol="independent"`, each researcher
  runs in an isolated empty directory and finishes before `reports_frozen` records SHA-256 digests;
  one bounded `:challenge` round runs before lead reconciliation (`## Evidence`, `## Agreement`,
  `## Dissent`) and deterministic `verify_independent_protocol`.
- **A pass belongs to the exact candidate it judged.** Gates bind verdicts to `candidate_rev`
  captured before execution, reject late green reviews after repair advances the candidate, require a
  real deliverable (worker exit `0` alone cannot deliver) and report the first unmet requirement via
  `verdicts.py:primary_rejection_finding` even when `findings[0]` is positive.
- **Apply a message to a running run, or decline it in one sentence.** Models, team and limits
  never change through a note: `team_followup.py` opens a new plan or says why not. Only a
  reviewer's own `reply` counts as `answered`. A step's report never does.
- **Decide from the request whether failures at the start are part of the job.**
  `project_intent.failure_scope` answers `all`, `related` or `none` for single builds and teams.
  A failure is cleared only if that same test runs again and passes. A deleted, renamed, skipped or
  uncollected test is lost evidence. By day, another repair needs progress since the last one
  (`verification.stalled`) and an approved allowance. A failing required check never passes. A
  test that the check sandbox blocks is left out of repairs and never counts as passed.
- **Say what stopped a run, where and what to do next, in that order.** `flow.py:_stopped_by`
  records it and `ending.py` words it once for the page, the terminal and the history. Resume
  says what would be different. If nothing would, it is not the main action. Stage does not start
  a run again while the limit that stopped it is unchanged.
- **Leave the owner's code to the owner.** A planner reads the project's notes before any builder
  starts, unless the plan has none and says so. If the request needs code that they keep for the
  owner, the run stops and names the file and functions (`owner.py`). Only his own choice in Stage,
  or that line in his task, allows it. It covers exact names and one run. Agent text, notes, mail
  and “go ahead” never do.
- **Order shared-out work only by recorded `depends_on` commits.** Unordered cross-part reads are
  flagged before builders run (`handoffs.py`), dependents start from accepted commits and the
  post-merge check gates delivery.
- **One process owns a run, and whoever judges did not build it.** Runs take an exclusive file lock;
  reviews by any provider that modified the candidate are labelled a second look, not independent.
  Only overnight may both tools write a change. Then both have to approve it, so each part is
  approved by the tool that did not write it.
- **A build needs a branch.** With a detached HEAD it is refused in the plan, at launch and in the
  terminal (`build.require_branch`). Questions and plans of checks are not.
- **Account before dispatch and respect stops.** Missing tools and unpriced models under `limits.usd`
  fail before spending. Nested calls and retries share the parent budget; unknown or interrupted USD
  charges halt across resume; unknown costs never render as `$0`. Only supervised runs replace a lost
  worker (at most twice, within the run's own hours), respecting `STOP` and quota pauses.

## Request-to-result file map

| Path | Responsibility |
|---|---|
| `stage/app.mjs`, `stage/conversation.mjs`, `stage/timeline.mjs` | Stage controller, conversation, checked proposals and chronological execution evidence. |
| `stage/composer.mjs`, `stage/panels.mjs` | Advanced workflow and limits editor with undo, Queue, Usage and Git diff panels. |
| `stage/conversation.mjs`, `stage/timeline.mjs`, `stage/evals.mjs` | Conversation rendering, run timeline and evaluation panel. |
| `stage/graph.mjs`, `stage/layout.mjs`, `stage/view.mjs`, `stage/people.mjs` | Fold `events.jsonl` into live graph state (including independent swarm challenges and mail), layout and canvas rendering. |
| `watch.py` | Local `127.0.0.1` HTTP server, strict `STAGE_POLICY`, intent/proposal/queue/run APIs and live workflow mail (`tell_flow`). |
| `intent.py`, `recipe.py`, `workflows.py`, `workflows/` | Zero-probe local intent routing, role-conflict detection, revision hashing, build/answer proposals and workflow templates. |
| `workflow.py`, `launch.py`, `jobs.py`, `detached.py`, `awake.py`, `power.py` | Workflow schema and budget checks, revision-bound subprocess launch/resume, persistent queue worker, overnight supervision, idle sleep and the charger. |
| `flow.py`, `night.py`, `verdicts.py`, `handoffs.py`, `owner.py`, `ending.py` | Graph execution engine, overnight repair rules, candidate-bound gate judging, rejection summaries, `sent`/`received`/`answered` mail, dependency handoffs, code kept for the owner and the last words of a run. |
| `swarm.py`, `build.py`, `ask.py` | Divided and `--protocol independent` swarms, isolated Git worktree builders with protected paths, and direct/continued Q&A. |
| `verification.py`, `loopback.py`, `_check/` | Baseline comparison, environment diagnostics and sandboxed localhost integration tests. |
| `evals/` | Isolated comparisons, authentication, budgets and local results. See [evaluation protocol](docs/EVALS.md). |
| `agents.py`, `allowance.py`, `streams.py`, `pricing.py`, `coderun.py`, `process.py` | Single provider dispatch boundary, CLI/API stream parsers, list-price accounting and macOS sandboxed execution. |
| `context.py`, `context_mcp.py`, `registry.py`, `catalog.py`, `version.py` | Selective shared project records and MCP server, zero-probe model discovery, explicit probe cache and server/worker source stamp. |
| `events.py`, `runs.py`, `history.py`, `projects.py`, `sessions.py` | Contiguous `events.jsonl`, run locks/inbox/`STOP`, run summaries, recent repositories and pin/group metadata. |
| `tests/`, `tests/js/`, `tools/stagecheck/` | Offline Python suite (`test_intent_safety.py`, `test_flow.py`, `test_swarm.py`, `test_watch.py`), Node tests, headless Chrome exercise and opt-in `test_live.py`. |
