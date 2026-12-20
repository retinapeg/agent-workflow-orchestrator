# Agent Workflow Orchestrator handoff

## Start here · 20 December 2026

**Canonical checkout.** Use `~/Projects/agent-workflow-orchestrator` and its own `.venv`.
Open **Agent Workflow Orchestrator** from the Dock or Spotlight. The native window owns its
own loopback server. A running instance can keep the old Python code across a checkout
or install. Preserve unsent drafts before quitting it. Rebuild native changes with
`.venv/bin/team app --install --dock`. After relaunch, compare the Stage header and that
window’s `/api/version` with Git HEAD. Stop or finish active work before switching branches.

**Release path.** Develop on `testing`, verify the candidate on `staging` and promote that
exact commit to stable `main`. These are the only permanent GitHub branches. Use temporary
local worktrees for isolation. Obtain explicit permission for any permanent feature branch
and follow [AGENTS.md](AGENTS.md) for publication and offline verification.

**Coding evaluations on testing.** Open Evals beside Queue and Usage. Read
[the protocol](docs/EVALS.md), then `evals/plans.py`, `worker.py`, `trial.py` and
`isolation.py` under `src/agent_arena/`. Reproduce the scripted comparison with
`env -u TEAM_LIVE .venv/bin/team eval offline --tasks 6 --repeats 2 --max-calls 60 --wait`.
The 36-trial exercise produced 12 complete groups, caught the synthetic planner change
and exercised Stage checkpoint recovery. Chrome exercised rotation, details, draft
preservation, Stop and restart in a private home. Run
`env -u TEAM_LIVE .venv/bin/python tools/stagecheck/evals.py` to repeat it.
Offscreen WebKit rendered the sheet after the test finished its paused animations.
A macOS idle run deferred setup and stopped at its wall limit. With a controlled
idle signal, both scheduled rounds completed.

**Evaluation sign-in.** Run `.venv/bin/team eval preflight --billing subscription`.
The installed clients confirmed subscription sign-in under the same temporary-home
rules as the writer with networking denied. Claude needs its macOS keychain helper.
Codex needs its file login and a separate temporary directory. The API path passed
local client selection with synthetic keys and mocked model listings. Real API
access, model reporting and live costs are unverified. The failed pre-dispatch
panel reproduced offline with the same inputs. Live preview retains that panel.
Use explicit billing flags on `plan-live` and a fresh one-use approval before
spending. See [authentication and limits](docs/EVALS.md). Gemini has no runtime.

Offline verification passed with 656 Python tests, 20 opt-in live skips and 66
JavaScript tests under both discovery commands. The workflow, engineering recovery,
conversation and Evals checks passed. WebKit displayed the original failed batch
with its legacy subscription label and zero completed trials.

**Daily use on testing.** Stage opens to a conversation with projects and run history
on the left. Advanced shares its prompt, proposal, execution and approval checks. Drafts
and unsent text are temporary. Discarding a draft requires confirmation. Completed work
and continued questions use existing logs. The timeline links a local explanation to the
specific failed attempt and shows the final verified test count when available.

**Working project requests.** “Get the demo working” now opens an engineering proposal
locally. “How do I get the demo working?” stays read-only. For a matching earlier
read-only answer, **Preview engineering plan** or “Go ahead” recovers the original
user request into a new draft. Stage checks the recorded folder identity when present.
Agent suggestions do not become task instructions. Execution still requires approval.
Builders should exercise the usable path, respect owner-reserved work and report blockers.

**Branch requests and unchanged results.** In conversation, recognisable branch and pull
request merge instructions stop before a model call. Stage names the selected checkout and
any different local or cached main commits. It never fetches to answer this question.
For a separate working-app request followed only by merge instructions, **Preview local
work only** offers the original local wording for approval. Other constraints keep the
message intact for revision. This is a routing aid. Stage has no pull request merge action.

The timeline now reads recorded file paths for each builder attempt. An unchanged commit
with the same required failures stays failed. The result and local follow-ups explain the
original branch, the failure count and what Resume would retest. A different failure on
the same commit also stops automatic repair. Preserve the checkpoint and run a new task
in the intended checkout if the branch or starting commit needs to change.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/conversation.py` to reproduce
the headless Chrome journey with local stand-ins. The browser exercised both recovery
paths without dispatch and took a fresh demo request through a failed test,
steering, Pause, Resume, independent review and acceptance. The destination matched the
reviewed commit and passed four tests. A separate change passed the same tests but
failed review. Stage showed the blocking finding and withheld acceptance. An offscreen
WebKit check reached the approval screen without launching work.

**Native folder selection.** Projects +, ⌘O, Finder drops and the Dock use the same
project selection. Opening a different project parks a populated draft. Ordinary folders
support read-only questions. Stage never initializes Git. Edits still require a committed
checkout. The native window test used a disposable profile and a real Desktop folder.
It covered the picker, cancellation, a file URL drag, cold folder launch, restoring a draft
and switching to Advanced and back. Chrome exercised the typed path fallback, read-only
approval and blocked edit. The offline gates passed with 554 Python tests, 20 skipped
live tests, 61 JavaScript tests under both discovery commands, the Advanced browser
journey and crash recovery. No provider calls, promotions or pushes were made.

**Build scope and baseline.** On sandboxed macOS runs, the approved checks now run
against the original commit before dispatch. Workflow checkpoints keep this evidence
separate from candidate gates. Reproduce the regression with
`env -u TEAM_LIVE .venv/bin/python -m pytest -q tests/test_scope.py tests/test_verification.py`.
A private bundle replay confirmed that `76c74a49` stopped an unchanged failure after
the first build. It lacked a general scope boundary. The new guard also refused a
repair adding an unrelated production file in a copy of the legacy history. Keep the
original run intact. A new request can specify an exact `Approved paths` list as described
in [README.md](README.md). Review the complete diff for changes within existing files.

**Engineering check recovery.** On `testing` the macOS check sandbox retains its network
deny rule. Direct pytest uses private temporary storage and a bounded socket service for
its own ephemeral loopback TCP listeners. The preflight exercises secure directory opens
and a TCP exchange. Read `build.py`, `loopback.py`, `_check/team_check_loopback.py` and
`verification.py` before changing that boundary. Read-only recovery diagnostics compare both
clean copies within the remaining check timeout. A shared blocker leaves a failed gate,
even after recovery.
No real provider is needed for `tests/test_check_sandbox.py`, `tests/test_verification.py`
or the two-commit recovery fixture in `tests/test_flow.py`.

For a saved failure use `team flow --resume RUN --verify-only` on macOS. It holds a
read-only lock, checks the checkpoint, journal and Git identities, and compares the direct
Python suite in a disposable clone. It refuses ambiguous or edited evidence. Check-only
just validates the workflow. Neither command continues agent work or enables acceptance.
An offline replay of a real failed project exercised the saved command and 104 TCP
connections. The original history and branch stayed unchanged. A separate intermittent
concurrent file-creation failure appeared on both revisions. Inspect all failures before
authorizing a real resume. Reopen the desktop app after preserving drafts to load the
updated worker code.

**Offline verification for scope and recovery.** Ruff and mypy passed. Python passed 584 tests
and skipped the 20 opt-in live cases. Both Node commands passed 62 tests. The Advanced,
engineering recovery and conversation exercises passed with local stand-ins. Headless
Chrome showed the file confirmation for the reviewed commit. A separate change passed
its tests but failed review and could not be accepted.
The crash exercise recovered the repair and spent its remaining simulated call on review.
The scope and comparison suite passed all 17 cases. No live provider ran.

**Consolidation.** The integration base is `7d67be53`. The interrupted Stage work was
superseded. The former control ledger, mobile interface, ring experiments and autonomous
engineering runtime are historical. Their data formats and scheduling differ from Stage.
The release retains the desktop engine with narrowly adapted verification safeguards from
`d904230e` and `444518e2`. Recovery histories remain in private backups.

**Engineering milestone (offline).** Review and model verification now require a
successful, complete provider response containing one JSON verdict. An approval has
`"approved": true` and `"findings": []`. Blocking findings require rejection. A live note
can have a separate `reply`. Unusable responses never leave the checks to approve alone.
Review retries respect `limits.retries`. Conflicting streamed verdicts, API errors and
missing final API answers block approval.
Place final gates after a merge since reviews of separate parts cannot approve a later
commit. The tests use local providers only.

**Test integrity.** All writing steps restore tracked tests and explicit `protect` paths
from the starting commit, including committed edits and deletions. Checks and reviews
use separate clean checkouts of the same commit. Each command must be self-contained.
Use `protect` for custom wrappers, fixtures and nonstandard tests. Verify the starting
commit contains them. These controls assume trusted Git metadata and check commands.
Builders cannot replace project instructions, assistant configuration or skill instructions
for the next agent. Direct pytest and unittest checks must report at least one actual pass
in a standard summary. Verification records the count for resume and Keep. Recheck older
Python runs without this evidence. Use an explicit command for ambiguous mixed suites.

**Acceptance.** Stage asks for confirmation of the full file list. The printed
`team accept` command pins `--revision` and repeats `--approve-path` for each file.
A positive code review must include `"scope_ok": true`. At least one reviewer must
be independent of every provider that wrote the candidate. Both entry points check the
original checkout, destination branch, clean base, chosen branch and full commit.
They match the command, reviewer identity, dispatch and reply to that commit in the
run log, then lock both Git refs before updating files. Older runs without this evidence,
review alone and a lone `true` cannot enable Keep. New proposals ignore the previous
review-only marker when discovering tests. Treat the run folder and local Git
configuration as trusted. Avoid other writers while applying a result.

**Engineering recovery.** `team flow --resume RUN_DIR` checks the checkpoint, destination
and candidate before continuing. Completed calls, commit identities, checks, repair
decisions and spend survive an interruption. An unfinished command can run again.
A lost call still consumes a slot and an unknown price blocks a dollar-limited run.
Manual recovery after an unsupervised crash charges the unobserved interval. Use
`--limit minutes=N` to extend the total if needed. Checkpoints from before this
change lack the integrity record and cannot be resumed. Preserve their branches.

**Reproduce the offline engineering run.** From this checkout run
`env -u TEAM_LIVE .venv/bin/python tools/stagecheck/engineering.py`. Add
`--keep .venv/leap-demo` with a new directory name to retain the repository and log.
Stage receives a plain-language request, discovers four frozen tests and calls local
Codex and Claude CLI stand-ins. The first fix fails on 1900. The worker is killed
after the repair commit and a fresh Stage server resumes it. The reviewer compares
800 years with Python's calendar and receives the remaining $0.10 of a simulated
$0.30 ceiling. The exercise refuses the failed SHA, accepts the verified one and
reruns all four tests in the destination. It uses no live allowance.

**Conversational requests.** With `conversational: true`, `/api/intent` routes code changes
to checked Engineering and project questions to a read-only proposal. Run evidence stays
local. Stage continues only successful answers in the original project. Approval binds
the prior log and selected sessions. A changed or missing session blocks dispatch, including
from the queue. Preview older queued follow-ups again. Each model can continue a turn
once. Open its latest answer or start fresh after a failed attempt, since providers may
change a session in place. This check uses the local run history. Keep CLI follow-ups
under the same `--out` root and use the original `--cwd` when the prior answer had one.
Offline tests cover revision binding and static test discovery without running
project interpreters. Engineering reuses approved checks and protected paths per checkout.
Review custom commands and older path-only settings before approval.

**Refining a proposal.** Send a follow-up to add a requirement or change the limits.
Use **Edit request** for replacement. Recheck the exact request under **Request to
approve**. A question about proposed limits stays local. A changed Git HEAD blocks
launch and prompts a fresh approval. Incomplete charges after a lost dispatch are
unknown in history and local answers, including when other agents reported their costs.
Routing uses local rules. Check the displayed roles, access, limits and test commands
when phrasing is ambiguous.

**Historical review.** The [audit](docs/AUDIT.md) covers `8ceb07cb` against baseline
`c60a3737`. The separate interrupted snapshot `e5d56dc0` is archived.

**Engineering controls.** Local regression tests now cover the original
[audit examples](docs/AUDIT.md#reproduced-on-the-review-target) for diagnostics, negated
edits and call limits. Explicit planner, builder and reviewer choices, independent review,
time, call, dollar, repair and provider retry limits are carried into the checked graph.
Engineering templates preserve selected roles. Provider exclusions apply to later
attempts and nested workers. Queue and worker startup recheck the destination and
approved inputs. Inspect the proposed graph, commands and limits before launch as
unrecognised wording remains possible.

**Implementation handoff.** Stage resolves intent locally before mutating a draft, blocks conflicting
saved role instructions in both UI and backend, protects pending limits, supports independent
research with frozen first reports and bounded peer challenge, binds gate verdicts to exact
candidates, routes live workflow mail to the actual answering step, repairs canvas graph editing
and undo, and consolidates Queue and Usage into Stage (`watch.html` and reproducible
`design/directions/*.html` preview outputs are retired). Offline Python, JavaScript, type, lint and
headless Chrome browser exercises pass; real-provider execution of the new opt-in live tests and
native `WKWebView` window click-through remain pending explicit live authorisation.

**Lineage and baseline.** Read [AGENTS.md](AGENTS.md) first, use [docs/MATRIX.md](docs/MATRIX.md)
for per-capability status, treat [docs/USABILITY.md](docs/USABILITY.md) as the historical
15 December 2026 usability audit, and see [docs/overnight-2026-12-15.json](docs/overnight-2026-12-15.json)
for the recorded eight-hour stand-in recovery run. The historical desktop baseline is
`c60a3737`, with source tree
`c019768d77263fc8382bc6ecb60c597f0c34b334` and tests tree
`9c39dc63f027323701c5fb630a37f04109e5e98b`.

**What changed.**

- **Zero-probe intent, role boundaries and revision binding (`intent.py`, `recipe.py`, `workflow.py`, `workflows.py`, `launch.py`, `jobs.py`, `watch.py`, `stage/`).**
  Conversation, workflow creation, undoable graph modification, engineering proposals and
  diagnostics resolve locally with **zero provider calls** across all five acceptance cases and
  paraphrases, with or without a remembered project. Ambiguous requests ask one clarifying
  question; follow-ups on a finished build answer from recorded evidence without opening a build
  draft. Reusable `node.role` is separated from task `instructions` (ambiguous saved instructions
  require `Retain`, `Edit` or `Remove`). Submitting `"Test whether the swarm interface works."` on
  a saved swarm carrying `"Solve x-1=0"` reduced unintended dispatches from **14 team + 2 verifier
  calls (16 total) to 0** while still allowing genuine algebra tasks. Launch, queue execution,
  resume and live edits verify `revision`, `repo_head` and conflict-free roles, stopping
  immediately on repeated conflict.
- **Pending limits and native folder hook (`stage/composer.mjs`, `stage/app.mjs`, `flow.py`).**
  `Validate` and outside clicks commit valid pending `Limits` edits (tested with 480 minutes,
  12 calls, 1 cycle, 0 retries, protected paths and context options) atomically or block visibly
  without losing edits, matching across save, reopen, start and resume. Stage calls the native
  `chooseFolder` handler when hosted in `macapp.swift` and falls back to path discovery in a
  browser.
- **Independent research, candidate-bound verdicts, mail and canvas editing (`swarm.py`, `verdicts.py`, `flow.py`, `stage/`).**
  `team swarm --protocol independent` (and workflow swarm nodes with `"protocol": "independent"`)
  runs researchers in isolated empty directories, freezes all Phase 1 reports (`reports_frozen`
  with SHA-256 digests) before one bounded `:challenge` round, reconciles `## Evidence`,
  `## Agreement` and `## Dissent`, and runs `verify_independent_protocol`. Gate verdicts bind to
  `candidate_rev`, reject late green reviews after repair, refuse delivery when a worker exits `0`
  with no deliverable, and report the first unmet requirement via `primary_rejection_finding` when
  `findings[0]` is positive. Workflow mail distinguishes `sent`, `received` and `answered`, skips
  command checks, shows the actual responder (such as `review` after `build` finishes) with inline
  evidence and secondary `<details>` JSON, and rolls back unanswered notes on stop. Canvas pointer
  node dragging, `.st-port` edge drawing and `Cmd+Z` / `Undo` (restoring removed steps, layout and
  all disconnected edges) edit the same graph as commands.
- **Cleanup and UI consolidation (`design/directions/`, `stage/panels.mjs`, `watch.py`).**
  Removed the four byte-for-byte reproducible `design/directions/{index,thread,stage,workbench}.html`
  builds while preserving `src/`, `reviews/`, `LICENSE` and rebuild instructions in
  [design/directions/README.md](design/directions/README.md). Ported Queue (`Add to queue`,
  hold/start, reorder, cancel waiting, clear finished), Usage (`Today`, `7d`, `30d`, `All`, daily
  charts, per-model totals, explicit unknown cost never shown as `$0`) and copyable terminal `git`
  diff/merge commands to `stage/panels.mjs`, retiring `watch.html` and `PAGE_POLICY`
  (`'unsafe-inline'`) while keeping `/classic` serving Stage under `STAGE_POLICY` (`script-src 'self'`).

**Historical verification at `8ceb07cb`.** See the [independent checks](docs/AUDIT.md#verification-boundaries)
for the results reproduced during publication.

- `.venv/bin/ruff check src tests design` and `.venv/bin/ruff format --check src tests design`: clean.
- `MYPYPATH=src .venv/bin/mypy --config-file pyproject.toml src/agent_arena`: **36 source files** clean (baseline 34; added `intent.py` and `verdicts.py`).
- `node --test tests/js` and `node --test tests/js/*.test.mjs`: **41 passed, 0 failed** (baseline 32; +4 composer, +2 stage, +3 panels).
- `env -u TEAM_LIVE .venv/bin/python -m pytest -q`: **329 passed, 20 skipped** (baseline 317 passed, 18 skipped; +7 `test_intent_safety.py`, +1 `test_flow_limits.py`, +1 `test_swarm.py`, +3 `test_flow.py`, and +2 opt-in live tests in `test_live.py`).
- `.venv/bin/python tools/stagecheck/workflows.py` plus an isolated headless Chrome end-to-end exercise across all 20 intent previews (5 raw + 5 paraphrases, with and without a remembered project: **0 provider calls**) and all 6 usability journeys passed with stand-ins. Existing-project engineering setup under matched deterministic checks and cross-provider review took **3 interface inputs to launch** (**4 through Summary evidence**) vs **48 observed inputs** in the historical audit; human active time saved remains untimed and is not claimed.

**Remaining limits and how the next agent or engineer continues.**

1. Verify `git status --short --branch` (expected branch and clean tree) and run the offline gates in
   [AGENTS.md](AGENTS.md) with `env -u TEAM_LIVE`.
2. **Pending live-provider and installed-window verification**: when authorised to spend provider
   allowance, run `TEAM_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q` (specifically
   exercising `test_independent_research_freezes_reports_before_challenge_and_reconciles` and
   `test_diagnostic_intent_blocks_stale_saved_role_before_real_provider_dispatch` against real
   Claude Code and Codex) and test `team app --install` native `WKWebView` `chooseFolder` selection
   before promoting any `partial` rows in [docs/MATRIX.md](docs/MATRIX.md) to `done`.
3. Architectural limits unchanged by design: Stage drives Claude Code and Codex (not Gemini), no
   arbitrary free-form topology synthesis beyond structured create/modify intents, no mid-run graph
   topology rewiring after `Start`, no automatic reboot recovery without `Resume`, and no
   provider-enforced hard USD billing cap (a final in-flight call can exceed `limits.usd`, and API
   list-price estimates remain distinct from subscription allowances).

**Workflow Pause (offline).** A running workflow advertises `can_pause` once it has a
checkpoint. `POST /api/pause?run=…` lets active steps finish, including nested calls.
Pausing a queued workflow also holds its queue, which resumes separately. A paused run
records `paused: true` and a stopped state. Resume continues the saved steps with the
same accounting. Stop still cancels active work.
