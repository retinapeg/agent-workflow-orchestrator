# Working on Agent Workflow Orchestrator

Standing instructions for any engineer or coding agent working in this repository. Current scope and
verification evidence live in [HANDOFF.md](HANDOFF.md); per-requirement status lives in
[docs/MATRIX.md](docs/MATRIX.md); [docs/USABILITY.md](docs/USABILITY.md) preserves the historical
six-journey usability audit. Update documentation and matrix rows in the same commit as code changes.

## Start here

1. Check `git status --short --branch` and `git rev-parse --short=8 HEAD`.
   Review `gemini/stage` against `publish/one-desktop-app` (`c60a3737`). GitHub defaults to
   an older `main`. Keep the authorised checkout intact and never fetch or publish private history.
2. Use [the audit guide](docs/AUDIT.md) for exact revisions, reproductions and evidence limits.
   Read [HANDOFF.md](HANDOFF.md) for the implementation handoff.
3. Verify offline first with `env -u TEAM_LIVE .venv/bin/python -m pytest -q`. Keep provider probes
   and live tests strictly opt-in.

## Rules

1. Work in one authorised checkout and branch at a time. Create no extra worktrees or background
   daemons, and touch nothing outside the checkout (`~/Applications`, `~/.team/runs`, real projects).
2. Never push, merge into `main`, force-push, rewrite history or delete branches unless explicitly
   instructed in the active conversation.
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
.venv/bin/python tools/stagecheck/workflows.py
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
  from recorded evidence without opening a new build draft.
- **Separate reusable role guidance from task objectives.** `node.role` carries reusable structural
  guidance; saved `instructions` carrying a conflicting task block preview and launch in both Stage
  and `launch.py`/`flow.py` (with explicit `Retain`, `Edit` or `Remove` for ambiguous instructions).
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
- **Order shared-out work only by recorded `depends_on` commits.** Unordered cross-part reads are
  flagged before builders run (`handoffs.py`), dependents start from accepted commits and the
  post-merge check gates delivery.
- **One process owns a run, and whoever judges did not build it.** Runs take an exclusive file lock;
  reviews by any provider that modified the candidate are labelled a second look, not independent.
- **Account before dispatch and respect stops.** Missing tools and unpriced models under `limits.usd`
  fail before spending. Nested calls and retries share the parent budget; unknown or interrupted USD
  charges halt across resume; unknown costs never render as `$0`. Only supervised runs replace a lost
  worker (at most twice within the original deadline), respecting `STOP` and quota pauses.

## Request-to-result file map

| Path | Responsibility |
|---|---|
| `stage/app.mjs`, `stage/composer.mjs`, `stage/panels.mjs` | Stage controller, workflow/limits composer with undo, and native Queue, Usage and git diff panels. |
| `stage/graph.mjs`, `stage/layout.mjs`, `stage/view.mjs`, `stage/people.mjs` | Fold `events.jsonl` into live graph state (including independent swarm challenges and mail), layout and canvas rendering. |
| `watch.py` | Local `127.0.0.1` HTTP server, strict `STAGE_POLICY`, intent/proposal/queue/run APIs and live workflow mail (`tell_flow`). |
| `intent.py`, `recipe.py`, `workflows.py`, `workflows/` | Zero-probe local intent routing, role-conflict detection, revision hashing, build/answer proposals and workflow templates. |
| `workflow.py`, `launch.py`, `jobs.py`, `detached.py`, `awake.py` | Workflow schema and budget checks, revision-bound subprocess launch/resume, persistent queue worker and overnight supervision. |
| `flow.py`, `verdicts.py`, `handoffs.py` | Graph execution engine, candidate-bound gate judging, rejection summaries, `sent`/`received`/`answered` mail and dependency handoffs. |
| `swarm.py`, `build.py`, `ask.py` | Divided and `--protocol independent` swarms, isolated Git worktree builders with protected paths, and direct/continued Q&A. |
| `agents.py`, `streams.py`, `pricing.py`, `coderun.py`, `process.py` | Single provider dispatch boundary, CLI/API stream parsers, list-price accounting and macOS sandboxed execution. |
| `context.py`, `context_mcp.py`, `registry.py`, `catalog.py`, `version.py` | Selective shared project records and MCP server, zero-probe model discovery, explicit probe cache and server/worker source stamp. |
| `events.py`, `runs.py`, `history.py`, `projects.py`, `sessions.py` | Contiguous `events.jsonl`, run locks/inbox/`STOP`, run summaries, recent repositories and pin/group metadata. |
| `tests/`, `tests/js/`, `tools/stagecheck/` | Offline Python suite (`test_intent_safety.py`, `test_flow.py`, `test_swarm.py`, `test_watch.py`), Node tests, headless Chrome exercise and opt-in `test_live.py`. |
