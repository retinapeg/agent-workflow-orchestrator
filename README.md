# Agent Workflow Orchestrator

Run a bounded group of text agents from Terminal. Independent solvers work on the same objective. A critic can inspect their answers, a synthesiser joins them, and Python checks the final answer against a supplied SHA-256 digest. SQLite records each call and its dependencies so you can inspect a failure or resume interrupted work. See the [current verification record](STATE.md) and [architecture decision](docs/DESKTOP_SWARM_ADR.md).

## Run the offline example

From the repository root, use Python 3.11 or newer.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
team swarm doctor
```

The example below uses scripted workers. Their first answer is deliberately wrong so you can inspect the failed check and the next round. The expected digest is SHA-256 of the two UTF-8 bytes `42`.

```sh
RUN=$(team swarm submit 'What is six times seven? Return just the integer.' \
  --agent offline --agent offline --synthesiser offline \
  --answer-sha256 73475cb40a568e8da8a045ced110137e159f890ac4da883b6b17dc651b3a8049)
team swarm start "$RUN"
team swarm events "$RUN"
team swarm resources "$RUN"
```

In the [recorded offline experiment](experiments/desktop-offline/summary.json), both zero-refinement runs failed the check, and both runs allowed one repair verified `42`. The four runs made 12 scripted calls in total. [Design and reproduction steps](experiments/desktop-offline/manifest.json)

For a subscription run, `doctor` distinguishes local CLI sign-in from permission to dispatch. Check the account's billing controls for paid overage or credit consumption after the included allowance. Once disabled, set `ARENA_CLAUDE_OVERAGE_DISABLED=1` or `ARENA_CODEX_OVERAGE_DISABLED=1` in the environment of the worker using that account. The variable records your confirmation. It cannot change the provider's billing settings.

Use providers marked available in `doctor`, for example `--agent codex:mathematical_reasoner --agent claude:independent_solver --critic codex --synthesiser claude`. The command accepts repeatable `--model PROVIDER=MODEL` overrides. The Gemini CLI adapter currently blocks live dispatch while its included entitlement cannot be verified. Google moved individual/free and AI Pro/Ultra subscribers off Gemini CLI on 18 June 2026. [Provider decision and source](docs/DESKTOP_SWARM_ADR.md)

Use `--adaptive` with at least two `--agent` entries to try the first solver alone. A passed public check ends the run immediately. A failed or missing check opens the independent branches and a join. Use `--repair-critic PROVIDER` for a critic who only runs after a failed check. Specify public development checks here. Held-out grading belongs outside the solver and scheduler loop.

## Operate a run

| Task | Terminal command |
| --- | --- |
| Save an objective and print its run ID | `team swarm submit 'OBJECTIVE' --agent codex` |
| Start or resume in the foreground | `team swarm start RUN` or `team swarm resume RUN` |
| Inspect active agents and graph dependencies | `team swarm agents [RUN]` and `team swarm graph RUN` |
| Follow ordered events in another Terminal | `team swarm events RUN --follow` |
| Pause new dispatches while active tasks drain | `team swarm pause RUN` |
| Change the provider of a pending task in a ready or paused graph | `team swarm reassign RUN TASK PROVIDER` |
| Cancel a required task or the whole run | `team swarm cancel RUN TASK` or `team swarm cancel RUN` |
| Request a global stop, then later allow new runs | `team swarm stop` then `team swarm clear-stop` |
| Probe and register an existing private SSH destination | `team swarm worker-add AIR_ALIAS --capacity 2` |
| Clear a quota hold after the provider confirms a reset | `team swarm confirm-quota-reset PROVIDER`, then `team swarm resume RUN` |
| List registered workers without contacting them | `team swarm workers` |
| Inspect usage or save an experiment record | `team swarm resources RUN` or `team swarm export RUN > run.json` |

Canceling an input invalidates its required join. A global stop applies to runs sharing this coordinator state directory. Clearing it allows new work. Ctrl-C interrupts the foreground coordinator. Wait for cleanup before resuming. The wall-clock deadline includes paused time. When worker capacity or credentials change, resume reruns preflight. A remote cleanup that cannot be confirmed is reported explicitly. Start/resume exit 0 for verified completion, 3 for a run needing attention, and 2 for a command or ownership error. Without an answer checker a completed claim needs review.

By default state lives under `.arena-control/swarm/` in the checkout. Use `team swarm --home PATH COMMAND` for a separate experiment. `submit --key KEY` makes identical submissions replayable. Set concurrency, call budget, time and refinement limits with `submit --help`. `./"Agent Arena.command"` opens the local preflight in Terminal.

Air registration is deferred at the owner's request. When resumed, it requires a working, host-verified private SSH connection and the worker CLI on its own PATH. The coordinator owns the database and dispatches structured jobs. Keep the run directory local to the coordinator. [Worker setup and recovery](docs/SWARM_WORKERS.md) · [Scientific evaluation protocol](docs/SWARM_EVALUATION.md)

For work that edits Git, the existing engineering controller accepts scoped builds for manually governed enrolled projects. Use its Terminal bridge to inspect the project, submit an engineering task, inspect verification, or cancel it. The swarm's text workers have no project tools. [Engineering task commands and permissions](docs/SWARM_CODING.md)

## Historical interfaces and experiments

The phone-operated Autobuild UI, contest workflows and synthetic campaign demo are retained for existing users and reproduction. The desktop swarm runs from Terminal without building the web frontend.

<details>
<summary>Autobuild, October 2026 evidence and earlier experiments</summary>

**A phone-operated autonomous software builder that runs on one Mac.** You describe a change in plain language and leave. A director model turns the request into an engineering specification; Codex CLI and Claude Code workers build it in isolated workspaces; sandboxed checks, a review by the other provider and an approval record decide what reaches the project's local `main`. No model ever decides on its own that work is verified.

<img src="docs/build-evidence/phone-running.png" alt="Phone view: build control with the current priority, persisted events and worker slots" width="280">

**Live results** (committed in [`docs/build-evidence/`](docs/build-evidence/), 28 October 2026):

| Run | Request typed on the phone | Request to verified staging | Integration |
|---|---|---|---|
| [First build](docs/build-evidence/first-build/timeline.log) | "Make this app easier to recognise on my phone. Keep everything else working." | 178 s (browser closed while it worked; UI acknowledged in 109 ms) | One tap to accept |
| [Parallel build](docs/build-evidence/parallel-build/timeline.log) | Two changes in one sentence | 669 s, Codex and Claude building concurrently | One tap to accept |
| [Zero-tap build](docs/build-evidence/zero-tap-build/timeline.log) | "Stop malformed server addresses getting through. Keep valid connections working exactly as before." | 210 s | Automatic under the project's policy, no taps |
| [Restart recovery](docs/build-evidence/restart-recovery/result.json) | Controller killed while two provider builds ran | Workers kept running; the restarted scheduler reconciled both | No duplicate or repeated build |

**Since those runs (28–29 October):** the phone app became one conversation with the director, whose replies turn into live build cards; every attempt has a build story and a transcript; there is a Mac activity view, history and a project archive; and `prune-workspaces` reclaims the disk space finished builds leave behind. Acceptance evidence for these releases is in [`docs/build-evidence/usability/`](docs/build-evidence/usability/).

## How a request flows

1. **Request:** the phone sends one sentence, which is persisted as a goal plus a director `plan` task.
2. **Director:** a model works read-only in a clone of the repository and returns a JSON specification. It is validated before anything runs: scope inside the project's enrolled authority, acyclic task dependencies, testable acceptance criteria. If the request is ambiguous, it parks with one question for the owner.
3. **Build:** tasks are claimed atomically using lease tokens, with scope-overlap guards and a per-project writer limit. Codex builds in a workspace-write sandbox. Claude returns whole-file operations that the controller applies after path validation. Frozen checks run in the macOS sandbox. Candidate files are fingerprinted before and after the checks, so nothing unverified can be committed.
4. **Review:** the other provider reviews the diff in a fresh context and must return `{"approved": bool, "findings": [...]}`. The director then judges diff, checks and review against the agreed outcome.
5. **Composition:** the candidate is applied to a staging branch, the checks rerun on the combined result, and an approval record covers every staged task.
6. **Integration:** under the `manual` policy the owner accepts on the phone. Under `auto_local_main` the controller integrates once every gate has passed. A fast-forward of local `main` uses intent and receipt files to survive a crash between git and SQLite. **Nothing is ever pushed.**
7. **Repair:** failed checks or review findings go back to the director, which writes one corrective task. Budgets are 2 repairs, 2 retries and 2 recoveries. A rate-limited account cools down and work may switch provider.

## What makes it safe to leave running

- **Deterministic gates:** a model's review can reject a candidate but can never rescue one that fails a required check.
- **Isolation:** every attempt runs in its own process group, in an isolated workspace at a frozen base commit, with a scrubbed environment. Protected paths and scope are enforced. The source checkout is never written except by fast-forward.
- **Durable state:** a SQLite (WAL) ledger records projects, goals, tasks, attempts, approvals, sessions and events, with optimistic revisions and an idempotent command log. Orphaned workers are verified by pid, create time and boot time before they are signalled.
- **Access:** the listener is loopback-only, exposed only inside the owner's Tailscale network (never Funnel). Each device pairs once with a one-time code. Sessions are HttpOnly/Secure/SameSite=Strict with per-device revocation; mutations need a CSRF token; Host and Origin are allow-listed; a CSP applies; secrets are redacted from transcripts.
- **Evidence on disk:** prompts, argv, transcripts, checks, diffs and receipts are stored with SHA-256 manifests. The UI never shows progress it has not recorded.

**Owner decisions it never takes:** enrolling a repository (done on the Mac, never from the phone), behaviour questions it cannot infer, remote publication, spending, and anything outside the enrolled scope.

## Stack

Python 3.11, FastAPI, SQLite, launchd login service; React 19, TypeScript and Vite for the UI, with live updates over server-sent events and dictation in the browser. Model routing picks provider, model and effort per task from the advertised model catalog, task risk and recorded outcomes. The codebase is about 38,000 lines of Python (14,000 of them tests) and 8,000 of TypeScript, with 350+ tests. Full detail is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). The threat model is in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), and operation is covered in [docs/MOBILE_BUILD_CONTROL.md](docs/MOBILE_BUILD_CONTROL.md).

```bash
pip install -e '.[dev,control]' && pytest -q
```

The suite runs offline with scripted providers and fake runners: no credentials and no model calls. A handful of tests need the real host (macOS sandbox and process-identity checks) and fail inside restricted sandboxes. See `docs/build-evidence/full-regression-*.txt`.

**Status:** alpha. It runs on one MacBook against the owner's own subscriptions. Engineering policies (compute routing, provider reserves) are recorded in [docs/DECISIONS.md](docs/DECISIONS.md); that is a policy record, not proof that every policy has shipped.

## Earlier work in this repository

The project began as a two-agent contest harness, and its core rule carried into Autobuild: plain code, not a model, owns pass/fail.

Do two coding agents catch each other's mistakes? Codex and Claude build the same task in separate worktrees, review each other's diffs, and plain code decides what passes.

**Result:** In the one recorded live Codex-versus-Claude contest, Codex's review caught a Unicode lowercasing bug in Claude's first implementation, and Claude fixed it in revision. That is one observation, not a rate; it motivated the controlled experiment in [agent_reliability_lab](https://github.com/retinapeg/agent_reliability_lab).

**Why it matters:** A model's review can reject a candidate but can never rescue one that fails a required check. Scoring reads only deterministic check results, so the harness, not the models, owns the pass/fail decision.

**Status of the contest harness:** its design fed into [institutional-ai](https://github.com/retinapeg/institutional-ai). Later additions (a single-agent `run` mode, task queues, a local control panel and an Anthropic API adapter) have only smoke runs (recorded in `STATE.md` and `results/`; the control panel was exercised only with fake CLIs) and no controlled results.

- Each agent works in its own Git worktree cut from one frozen commit, and every candidate is re-checked in a fresh detached worktree of its snapshot.
- 197 offline tests with scripted providers and fake runners; no credentials or model calls needed.
- The contest record is prose in [VALIDATION.md](VALIDATION.md); its audit archive is kept outside the repository.

**Run mode (October 2026):** the harness runs Claude Code or Codex headless on a task file, checks each step itself, prices each call from a user-supplied pricing table (unpriced calls are recorded as null) and writes a build journal per queue. See [docs/RUN_MODE.md](docs/RUN_MODE.md) for `run` and the cost ledger, and [docs/GUIDE.md](docs/GUIDE.md) for the control panel; the 4 October queue and build-journal notes are in the [historical state record](docs/HISTORICAL_STATE_2026-10.md).

```bash
pip install -e '.[dev]' && pytest -q      # 197 tests collected; all passed on 2026-10-06
```

[Technical details →](docs/GUIDE.md)

## AcquisitionOps: synthetic campaign orchestration

A separate, human-approved campaign workflow now demonstrates expected-value budget optimization, deterministic eligibility, durable SQLite approval and audit, an idempotent mock provider, restart recovery and delayed conversion outcomes. It uses frozen synthetic prospects and **scripted recommendations, with no live model calls or real delivery**.

```sh
PYTHONPATH=src python3 -m agent_arena.acquisition demo
```

This safe entry point does not invoke the coding-agent CLI, queues or worktrees. It starts a local dashboard with a fresh synthetic database. Dashboard browser verification remains pending because this recovery sandbox denies listener binding. The service/action tests and frozen evaluation run without a listener.

[Demo and limitations](docs/acquisition/README.md) · [Evaluation](docs/acquisition/evaluation/report.md) · [Architecture](docs/acquisition/architecture.md) · [Learning guide](LEARNING_GUIDE.md) · [Two-minute demo](docs/acquisition/interview-demo.md) · [Recovery report](RECOVERY_JOB_C_REPORT.md)

</details>
