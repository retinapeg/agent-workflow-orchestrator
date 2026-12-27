# Stage engineering handoff

Start with [AGENTS.md](AGENTS.md) for invariants, the module map and all required gates.
Use [README.md](README.md) for commands and [the matrix](docs/MATRIX.md) for evidence.
The consolidation target is a single `main` branch. During migration, repair on the existing
`testing` branch and verify its exact revision before promotion. Keep the original application,
drafts and runs until the replacement has been verified. Do not recreate retired branches.

**Canonical checkout.** Use `~/Projects/agent-workflow-orchestrator` and its own `.venv`.
Open **Agent Workflow Orchestrator** from the Dock or Spotlight. The native window owns its
own loopback server. A running instance can keep the old Python code across a checkout
or install. Preserve unsent drafts before quitting it. Rebuild native changes with
`.venv/bin/team app --install --dock`. After relaunch, compare the Stage header and that
window’s `/api/version` with Git HEAD. Stop or finish active work before switching branches.

## Parallel previews

Each linked worktree defaults to its own run root and an OS-assigned loopback port.
The source checkout takes precedence over the current directory. Root and port
overrides remain available. Keep one lead for the shared run and its delivery.
The queue of a separate development server is independent. A standalone repository
with separate Git metadata under a folder named `worktrees` keeps its ordinary history.
`tests/test_worktree_runtime.py` runs three loopback previews with a shared fixture home,
reopens a held queue and reads earlier history with an explicit root and port.
Run the offline gates on the integrated commit before promoting it.

## Team and swarm routing

A request to have Claude and Codex split the work and get a project working may
reserve one provider for independent review. An explicit assignment to both builders
keeps both. Inspect the actual proposal before approving it. A change in builder count
must update the plan or ask for clarification. Appending it to the task is insufficient.

**27 December 2026, offline.** The Stage HTTP exercise compared selecting Swarm
before and after entering a task. Both orders produced the same revision for two
workers, no Python and no repairs. Divide used a five-call limit and independent
research used six. With CLI stand-ins both accepted 42 and rejected 43. An edited
template stays intact when the request needs clarification. The first full suite
caught an ordinary objective (“Have the workers examine the data”) being mistaken
for a settings edit. The correction passed 82 focused tests, including the three
control-verb objectives in `test_intent_safety.py`. Tests in
`test_overnight.py` cover named co-writers, a three-builder edit that keeps the
12-call cap and the return through recovery, repair and the original tests.
The examples establish routing and fixture behavior only.

In the delayed independent exercise the slower CLI waits for the other reply
to appear in the event log. This tests opposite completion orders even when
process startup takes longer than the stagger. The nested spending test uses
the real dispatch journal with a scripted provider. It checks four $1.50
charges before the gate is refused and a single $0.25 charge on resume.
The three-preview exercise passed five consecutive runs with bytecode writes
disabled in the copied sources and the original startup deadline.

For releases, run the offline gates in [AGENTS.md](AGENTS.md) on a clean commit.
Record its full ID and the results locally. Check that the remote tip is its ancestor,
push the exact tested commit to `main` with a fast-forward and verify the remote ID.
With the app idle and drafts preserved, fast-forward the canonical checkout, run
`.venv/bin/team app --install` and reopen it. Verify the signature, native header,
`/api/version` revision and Python source hash, and confirm the original history.
Keep a single maintained branch and the original Dock launcher.

## Swarm verification

Start a new conversation without a project and try “Use a swarm of two agents to
calculate 19 + 23. No retries. Limit to 5 calls.” A blank Stage conversation already has a default solo proposal. The new request
should replace that empty preview and show two workers,
a lead and a verifier. The lead both plans and synthesises. Independent research instead
freezes all first reports before a challenge round, then reconciles and verifies.
“Test whether the swarm interface works” prepares a separate four-call diagnostic.
The arithmetic check reads the final line locally and costs no model call.

Run the offline Stage integration check with
`env -u TEAM_LIVE .venv/bin/python tools/stagecheck/swarm_check.py`. Its 12 loopback trials
launch the conversational plan and both Advanced setup orders with CLI stand-ins.
They vary worker and challenge order, check the server and worker revisions, and compare
the terminal, checkpoint, journal and HTTP results. Failed runs can retain diagnostic
files but must never enter delivery. This does not test live providers, the native UI
or overnight builds. Test those separately. Review the selected project and the
proposed branches before accepting a code change.

In both protocols, only a marked last line outside a code quote supplies `final.txt`.
A failed or unknown `--check` sets `ok` to false in the CLI result and run log. Divide
passes a failed member's partial report to the lead with the failure marked.
Independent requires every report and challenge, one freeze, matching dispatches and
populated Evidence, Agreement and Dissent sections. A separate gate must judge
correctness and disputed claims.

Resume charges an interrupted call and reuses completed replies and recorded calculations
for that visit. `tests/test_swarm_parallel.py` checks that an insufficient call allowance
starts nothing more and that each finished contribution reaches the lead once.
A standalone swarm binds its protocol and call cap to the approval. Switching a
two-worker, code-free run from divide (four calls) to independent (five) requires
a fresh approval. Use Advanced for time and dollar limits. The Advanced workflow
binds the protocol in the graph and adds a separate verifier call.
`test_swarm_recipe.py` covers stale approval and a cap below the required calls.

When iconutil rejects an otherwise complete icon set, the installer packs the ten
rendered PNGs into an ICNS family. Check the installed icon, signature, launcher and
running revision together. A valid bundle alone does not identify the Python it launches.

## Trace a request

Paths below start in `src/agent_arena/`. Conversation and Advanced share a draft and
approval checks. The shipping UI lives in `stage/`. Historical prototypes under
`design/directions/src/` are excluded from default ripgrep searches by `.ignore`.

| Change | Start here | Focused check under `tests/` |
|---|---|---|
| Prompt to proposal | `stage/app.mjs` submit → `watch.py` /api/intent → `intent.py` _resolve and `project_intent.py` action, repository_action | `test_intent_safety.py` |
| Project checks and recovery | `recipe.py` detect_checks → `intent.py` _checks_proposal, _failure_plan → `workflow.py` validate → `flow.py` _route | `test_project_checks.py`, `test_flow.py` |
| Branch before approval | `intent.py` branch_notice, proposal_stamp → `stage/conversation.mjs` | `test_branch_notice.py`, `js/branch-notice.test.mjs` |
| Draft, roles and limits | `stage/conversation.mjs` renders, `stage/composer.mjs` edits, `launch.py` checks the revision | `js/composer.test.mjs` |
| History and execution | `stage/app.mjs` openRun → `stage/timeline.mjs`, `history.py`, `events.py` | `test_history.py`, `js/conversation.test.mjs` |
| Changes, Queue and Usage | `stage/panels.mjs` diffHTML, terminalDiffHTML and sheet renderers | `js/panels.test.mjs` |
| Execution and review | `flow.py` step handlers, `build.py` worktrees, `verdicts.py` findings | `test_flow.py`, `test_scope.py` |
| Engineering teams | `team_followup.py` fresh proposals, `team_mail.py` scoped MCP notes, `team_recovery.py` planner decisions | `test_team_followup.py`, `test_team_mail.py`, `test_team_recovery.py` |
| Agent logs and handoffs | `handoffs.py` ownership, `flow.py` commit checks and mail receipts, `stage/agent-log.mjs` per-agent replay | `test_handoffs.py`, `test_flow.py`, `js/agent-log.test.mjs` |
| Task-free Research | `stage/research.mjs` → `/api/research` → `research.py` → `flow.py` _research_turn and `agents.py` | `test_research.py`, `test_eval_auth.py`, `js/research.test.mjs` |
| Sandbox and baseline | `loopback.py`, `_check/team_check_loopback.py`, `verification.py` compare | `test_check_sandbox.py`, `test_verification.py` |
| Failures at the start and progress | `project_intent.py` failure_scope → `build.py` capture_baseline, run_build_checks → `verification.py` stalled → `flow.py` _route | `test_starting_failures.py`, `tools/stagecheck/outcomes.py` |
| Code kept for the owner | `owner.py` → `flow.py` _do_plan, `build.py` kept_for_owner → `intent.py` _ask_owner, _failure_plan → `stage/timeline.mjs` | `test_owner_code.py`, `tools/stagecheck/outcomes.py` |
| How a run ends, and Resume | `flow.py` _stopped_by → `ending.py` → `history.py` as_dict → `stage/timeline.mjs` resultHTML, `launch.py` resume | `test_endings.py`, `js/endings.test.mjs`, `tools/stagecheck/outcomes.py` |
| Overnight runs | `project_intent.py` overnight → `intent.py` _night_limits, _set_overnight → `workflow.py` validate → `detached.py` | `test_overnight.py`, `test_detached.py`, `js/overnight.test.mjs`, `tools/stagecheck/overnight.py` |
| Repairs at night | `intent.py` _other_tools, _add_recovery → `flow.py` _carry_on, _put_back, _morning → `night.py` | `test_night.py`, `test_night_rules.py`, `test_night_split.py`, `tools/stagecheck/overnight.py` |
| Usage limits at night | `agents.py` → `allowance.py` → `flow.py` _wait_for, _stand_by, _carried_on, _without_tool | `test_waiting.py`, `test_allowance.py`, `tools/stagecheck/overnight.py` |
| Power at night | `power.py` → `flow.py` _await_charger, _rest → `detached.py` supervise → `stage/conversation.mjs` batteryNote | `test_power.py`, `js/power.test.mjs` |
| After a restart | `app.py` serve and run, `watch.py` run → `detached.py` carry_on, _cut_off, _adopt, with the supervisor's `alive.json` and lock → `flow.py` _open, _going_down, _recover_results | `test_restart.py`, `test_detached.py`, `js/restart.test.mjs`, `tools/stagecheck/overnight.py` |
| Evaluation | `stage/evals.mjs`, `evals/` plans → worker → trial → isolation | `test_evals.py`, `test_eval_auth.py` |

**Routing limits.** “Get the demo working” proposes work. “Run the tests” proposes
isolated checks without a writer. “How do I get the demo working?” stays read-only.
“Take this over the finish line” is neither clearly a question nor clearly work. With a
project selected, `intent.py:_ask_reading` asks once whether to change the project or just
answer. `tests/test_work_or_question.py` holds a list of each kind. An open plan is closed only
by `project_intent.py:clear_question`, which is stricter than `action`: “maybe a captcha?” adds
to the plan or gets that question.
`intent.py:branch_notice` adds one sentence to every project proposal when the branch is
not `main` or lacks commits saved from `origin/main`. It never fetches or blocks, and it is
not part of the approved revision, so a fetch while a plan is open changes nothing.
`project_intent.py:overnight` decides whether a phrase such as “tonight” says when the agents
work or what the project does. It looks at the verb that leads the clause and at the words on
both sides. `_words` then drops an accepted phrase, so “keep going all night until it works”
routes like “keep going until it works”. `tests/test_overnight.py` holds a list of each kind.
`_refused` says what a “not” is about. “Don't push anything tonight” asks for no night, and
“don't wake me before 7am” keeps one. `not_overnight` hears only a “not” about the agents' own
work. `new_end` reads a later message such as “stop at 5am”, and `_of_the_run` tells it from the
hours of a shop. `named_limits` in a plan holds the numbers that such messages set, so they
survive a change to overnight and back.
An overnight plan has `overnight: true`, its own hours and calls, and no `max` on the edges
that send a refused result back. `workflow.py` accepts a missing `max` there only overnight.
`limits.cycles` follows the calls there. A smaller number is a cap that the owner chose
(`workflow.py:Flow.loops`, `open_limits`, `composer.mjs:repairCap` and `switchCycles`).
`_add_recovery` gives merged work a `repair` step, with a planner or without. `_unguide` drops
the planner if a later message leaves no room for one.
`other_tool` on a step names the second tool. `flow.py:_carry_on` judges each try, which is one
plan with its repair or one build, against the best version so far. `night.py` holds the rules
as plain data in `Walker.night`, so a restart goes on from the same decision. `_put_back`
undoes a try that helped nothing with a commit of its own and never rewrites history. A try
that fixed one thing and broke another is kept for the second tool. `night.py:_broken` finds a
check that ran at the start and cannot run any more, which a repair can undo. `answered` counts
an objection that a repair settled. The note `partial` marks a build whose step time ran out. The
checks judge what it finished, and `delivery.py` accepts that only overnight. `_ask_later` asks
again for a review without a verdict and for a plan that neither tool can give. `_go_without`
merges the finished parts if neither tool could build another one. `_left_out` lets repairs after
the merge touch the files of that part. `Walker.night` marks it as `unfinished`, and as `cut_off`
a first build that ran out of time. `_review_evidence` tells the reviewer of both, and `_morning`
says it if no step reviewed the change. `_morning` writes
what works and what is left into the last event, for the version that `_best` picks: the newest
whose earlier failures now pass, even if the run ended before its review. If both tools wrote
part of the change, `_do_review` needs both approvals and `delivery.py` checks both.
`Engine.waiting` holds one wait per tool, and `_tell_wait` words each one. `history.py` and
`graph.mjs` keep one per tool and one for the charger, and show it only while nothing works.
`Engine._overdue` holds the reset time that came for a model. A tool that repeats it at 03:20
as “3:00 AM” is asked with small calls and does not mean tomorrow.
`detached.py:_interrupted` decides whether an interrupted run may go on. A part that was set
aside does not count against the ones that can still finish.
For an automatic split with review, `controls.py` reserves a reviewer outside all
merged parts. Competing attempts are judged individually. Explicit roles take priority.
`project_intent.py:action` reads a message as a question, as work or as neither. Neither
includes a question with an instruction after it and a sentence that only describes the app.
`intent.py` then asks. `no_writes` is a ban on every edit. A ban on one thing limits the work.
While a plan is open, `clear_question` decides whether a question may close it. Anything else
joins the plan, or Stage asks and keeps the plan until the owner chooses. After an answer,
`continues` tells a reply to it from a go-ahead or a new instruction.
For a team request, `project_intent.py` separates delegation from the underlying
instruction. `intent.py` uses the existing plan → split build → merge → checks →
review → deliver graph. New team proposals set `require_files` on the build step.
Older workflows can still use text-only parts. Each builder receives the assignment
and its file list. The reviewer sees the combined diff, verdicts on that revision
and the paths each part changed from its own start. A dependent part from an older
checkpoint may have no recorded start. Its paths are then shown as unknown.
If a prerequisite stops, dependent work stays held until the prerequisite completes.
For a Python test command without a path, the planner and builder see the executable
Stage found. A login shell may have a different PATH. Only the checks Stage runs on
the merged revision count for acceptance.
New team and single-builder proposals can include a read-only recovery plan before
each repair and a full return through all checks and independent review. See
`workflow.py:_check_recovery`. By day a request for a whole working project gets up to three
repairs, other requests one, and a refused review one. All failure edges share the
recovery allowance (`workflow.py:recovery_calls` sizes the calls for it).
`project_intent.py:failure_scope` reads whether failures at the start belong to the
request. The baseline record keeps that answer. `verification.py:compare` then separates
cleared, remaining, new and lost tests. By day `stalled` ends the run after a repair without
progress. `remaining` words what is left. If a command names no tests, only a repair that
changed its output earns the next one. A test file that could not be loaded at the start and
that the project then skips itself is judged by its name (`_runs`), so it does not hold back
finished work unless the change touched it. While covered failures remain, the recovery
planner may name any tracked, unprotected file (`flow.py:_replan`). Otherwise repairs stay
within the existing diff. A subtest belongs to its test, and a class or file that cannot
start hides the tests inside it (`_listed_failures`, `_unloaded`). `since_repair` counts a
file that loads again as progress and never calls a test broken that had not run before.
A module that the tests import and nobody has written yet is work if the request covers it
(`build.py:_unwritten`). `verification.py:_refusals` judges each failing test by the error
that ended it. If the check sandbox refused it, no repair is sent for that test
(`blocked_tests`). The others are still repaired, before building as well as after. When only
blocked tests are left, or nothing else failed, the run stops. The message names the path, the program
or the network and the tests. A team request for a tested project on a red baseline still
requires an assigned implementation target per failed suite.
Every new build starts with a planner unless the request refuses one or its call limit
leaves no room. If the request needs code that the project's notes keep for the owner, the
planner names it and `flow.py:_do_plan` stops before any builder. `owner.py` checks the
claim against the notes and words the stop. A claim that it cannot read stops the run too.
`owner.refusal` notices a blocker by the shape of the reply, never by its prose, because one
builder would be handed any reply as its plan. A reservation given only in prose is missed.
Then just the builder's and the reviewer's own instructions protect the code.
Permission is one line in the approved request
with exact functions. **Allow for one run** writes it, and a request copied from that run
loses it, on the page too (`composer.mjs:withdrawn`). A direct build checks this only when it
has a planner, and its proposal says so otherwise. Peers can exchange
bounded run-local notes through the context MCP server. They confer no permissions.
The mailbox records the first retrieval under the same lock as sends. The controller
mirrors both events into the journal. Agent logs replay recent events per dispatch,
including the lane and visit when models repeat. New split plans reject ambiguous paths.
Work on a shared file must follow a dependency. Dependents and integration use recorded
commit IDs and fail closed on branch drift.

**Research mode** uses the same local launch revision, lock, ledger, journal and
checkpoint. Its fixed graph binds 2–4 seats, 1–8 sequential rounds, 1–60 minutes,
a required dollar stop and zero retries. Participants may pass. Each turn starts an
empty sandbox with subscription preflight and no project, MCP, tools or saved client
session. Only validated notes and group messages can be published. Keep this path
separate from project context, the operator inbox, the queue and task-based research.
Completion is recorded as `unverified` because there is no deliverable to accept.
Only Claude Code currently meets the tool-free requirement here.

The automatic path uses the approved graph. Switching a guided build to a team or
reconfiguring a team from its run needs fresh approval and revalidates the original
checkout. A live source run continues. `team_followup.py:undeliverable` declines other
messages about the run itself in one sentence, on the page and in `watch.py:tell`. `about_run`
declines those that may be about the code, and the page can still send them as a note. A note
that only names a model or an agent goes through. It is declined if it asks to change one.
In `flow.py`, `received` says which step read a note. Only a reviewer's own
`reply` field counts as `answered`. A note that no builder could act on ends as `missed`
(`test_live_messages.py`). Only plans with `suggested_limits` can
automatically resize new guided proposals. The Limits form clears that flag. When
reopening an older split without recovery, its former default can be recognised
by builder count and original request. Stage shows the change before approval.
Startup smoke checks are temporary. Free text
can be ambiguous, so inspect the checked objective, branch and commands. Stage has no
PR merge action. Ordinary folders support read-only questions.

## Verification and recovery

On macOS, approved checks run on the base before dispatch. Direct pytest uses private
temporary storage and bounded loopback TCP with external networking denied. It ignores
configuration above the checkout. Commit fixtures, wrappers and custom tests at the
base and include them in `protect`. A shared failure still blocks acceptance. Review
the complete diff. When tracked test inputs differ from the commit or local settings
could mask a suite, automatic discovery asks for the full command list. Explicit
commands and saved custom wrappers remain available. The conversation checks new
commits for additions before renewing approval of automatic plans.
New grouped engineering plans evaluate the series before taking a repair edge.
Baseline blockers take precedence. A suite that the sandbox or the system refused
(`environment` on its attempt) does not hold back the repair of another and never
passes (`flow.py:_route`). A failed or empty writer cannot
win a race or start a review. Preserve the isolated branch for inspection.

**Acceptance.** Stage asks for confirmation of the full file list. The printed
`team accept` command pins `--revision` and repeats `--approve-path` for each file.
A positive code review must include `"scope_ok": true`. Every provider that wrote part of
the candidate needs an approval from another provider. By day that takes a reviewer whose
provider wrote none of it. Overnight, if both wrote, both approve. Both entry points check the
original checkout, destination branch, clean base, chosen branch and full commit.
They match the command, reviewer identity, dispatch and reply to that commit in the
run log, then lock both Git refs before updating files. Older runs without this evidence,
review alone and a lone `true` cannot enable Keep. New proposals ignore the previous
review-only marker when discovering tests. Treat the run folder and local Git
configuration as trusted. Avoid other writers while applying a result.

For diagnostics use `team flow --resume RUN --verify-only` on macOS. It compares clean
copies without dispatch or acceptance and preserves the checkpoint. It replays the whole
group if all commands are direct pytest or unittest. Missing baseline evidence cannot pass. Ordinary
Resume can spend remaining calls. Unknown charges block dollar-limited runs. Pause lets
active steps finish. A held queue resumes separately. Stop cancels active work.

**Endings.** `run_finished` records `stop` with `what`, `where` and `next`, and `resume` with
`same`, `say` and any `limit` to raise, with the `least` that is enough and any limits `also`
used up. `ending.py` words both once for the page, the terminal and the history, also for runs
recorded before this. `reason` keeps the engine's own words. `_culprit` picks the walk that
ended the run. `_outlook` reads the walks that Resume would start, which can be others.
`_unfinished` treats a call that the run's minutes or dollars ended as unfinished, so its reply
is not kept and Resume makes it again. `_kept_back` holds the lanes that a limit really stopped.
Any other failed step keeps its own reason, whatever limits were reached meanwhile. `_dead_end`
finds a needed part that failed for good. Such a run ends as failed and is not resumable.
`_ready` finds work that passed every step but was not delivered. Resume delivers it without an
agent. `Walker.left` marks what a builder had committed by itself before it was cut off. Resume
starts that step again without it. For a lost worker, `ending.cut_short` reads the checkpoint
and, for a supervised run, its supervisor's last sign of life. `runs.py:write_whole` syncs both
before they replace the old ones, so a power cut leaves no half of either.
Stage refuses to resume a run while a limit that stopped it is unchanged. `team flow --resume`
does not. The page makes Resume the main action only if something would be different.
`test_endings.py` takes each kind of ending that offers Resume, resumes it unchanged and
compares the result with what Resume had said.

If worker shutdown is unconfirmed, check the process ledger and preserve the worktree
before manual recovery. The supervisor checks for strays without replacing that worker.

After a queue worker dies, `jobs.py` checks the detached process start time before its
first event, then follows the original start record and run name across PID reuse. The
next item waits through supervisor replacement. When Stage recovers a queued run, its
supervisor can restart that queue after the run ends. Pause and Stop hold the queue
even before the next page refresh. Clear keeps a run awaiting recovery. A damaged
queue file needs inspection before more work can be added. The offline tests in
`tests/test_recovery_parallel.py` use scripted jobs and disposable processes.

**Reproduce the offline engineering run.** From this checkout run
`env -u TEAM_LIVE .venv/bin/python tools/stagecheck/engineering.py`. Add
`--keep .venv/leap-demo` with a new directory name to retain the repository and log.
Stage receives a plain-language request, discovers four frozen tests and calls local
Codex and Claude CLI stand-ins. The first fix fails on 1900. The worker is killed
after the repair commit and a fresh Stage server resumes it. The reviewer compares
800 years with Python's calendar and receives the remaining $0.10 of a simulated
$0.30 ceiling. The exercise refuses the failed SHA, accepts the verified one and
reruns all four tests in the destination. It uses no live allowance.

See [browser exercises](tools/stagecheck/README.md) for conversation and Evals checks.
Run `env -u TEAM_LIVE .venv/bin/team eval offline --tasks 6 --repeats 2 --max-calls 60 --wait`
for the scripted comparison. Follow [the protocol](docs/EVALS.md) for explicit billing,
preflight and one-use approval. Keep live results separate. Gemini has no runtime.

**Working project from one sentence (22 December 2026).** Offline stand-ins only. No model
was called. In Chrome, one typed sentence on a project with failing tests led through
repeated repairs to an accepted commit. The same exercise covered a stop without progress, a
run that went on after its limit was raised, code kept for the owner with and without
permission, and a project whose six real failures were repaired before the run stopped on a
test that the check sandbox blocks (`tools/stagecheck/outcomes.py`). All offline gates passed, with
2,308 Python tests, 146 Node tests and 20 opt-in skips.
Unverified: whether a real planner finds a reservation in ordinary notes, whether real builders
keep making progress over three repairs and whether a real reviewer answers notes.

**A night with nobody there (22 December 2026).** Offline stand-ins only. In Chrome,
`tools/stagecheck/overnight.py` types one sentence and approves the plan for eight hours and
240 calls. Nothing touches the run after that. It needed five repairs, waited for a usage
limit of Claude and one of Codex, and lost its worker during a test. Then the supervisor and
the worker were killed in the middle of a builder's turn and the app was closed. When the app
opened again, the run went on from its checkpoint by itself. Its commit passed the project's
own tests in a fresh clone. `tools/stagecheck/endurance.py` ran for eight hours on an earlier
version of the engine (`docs/overnight-2026-12-15.json`). After a change to the engine, repeat it
with `--seconds 3600`.
Unverified: a real restart of the Mac (the time of its last start came from a stand-in), a real
battery at 20 percent, the words that the real tools use for their limits, which come from their
documentation and from reports, and whether real builders fill a night with progress.

**Concurrent peer exchange (27 December 2026, offline).** `test_exchange_parallel.py`
starts local MCP processes for two runs with the same builder addresses. They share
project entries but exchange notes only within each run. Repeated reads produce one
receipt per message. A symlink in place of the run directory or duplicate JSON fields
cannot redirect mail. Pasted Unicode line separators stay inside project records.
An unfinished last record blocks appends until repaired, leaving earlier entries readable.
This exercise made no provider calls.

Private and shared entries with identical text now keep separate IDs and provenance.
Retries still recognise older IDs within the original scope. The store skips records
with duplicate JSON fields, and a bundle with duplicate fields fails before import.
`test_context.py` and `test_context_mcp.py` cover both write orders, reopening,
lookup and export. Both previously blocked context tests passed in the local shell.

**Peer exchange and observation (21 December 2026).** Two subscription Codex builders
worked concurrently in separate worktrees on a synthetic library. A fixed plan assigned
one module each. Both sent and retrieved notes. Five of eight tests failed before
the build and all eight passed after integration. The three-step allowance covered
the recorded fixture plan and both builders. It ran out before independent review.
Nothing was accepted. The peer markers were also present in the plan. For a stricter
exchange check, `tools/stagecheck/team_exchange.py` generates values during execution.
It also tests ordered writes to one file and blocks an out-of-scope write.

Ruff, formatting, mypy and the offline gates passed. Python passed 1,083 tests with
20 opt-in skips. Both Node commands passed the same 107 tests. Chrome exercised
the log controls at 500 and 860 pixels and checked the new project selection
before inspecting its approval. Separate offline stress tests covered three
four-builder runs with 36 addressed exchanges and a four-seat Research session
with two pauses. Each of the 32 turns received only its own earlier notes and
the prior group messages. These stress tests used stand-ins.

The initial mixed-provider trial stopped at Claude sign-in. A separate live observation
attempt failed at CLI startup and stopped on unknown cost. Keep both results separate
from the successful Codex exchange. Network-denied reproduction identified the CLI's
shared temporary path. Isolated clients now set `CLAUDE_CODE_TMPDIR` to their own scratch.
Local status confirms a cold start at most once, checks reported expiry and stops
before inference on an unverified subscription. A login failure at dispatch blocks
further fan-out and retries. A live task-free turn still needs a current Claude login.
Research shows “No agent calls” only if the journal confirms zero starts and there
are no agent events. Unknown charges after a launch remain unknown. Chrome checked
the signed-out path from `/research` through reopening the session, using a stand-in.
See the [browser exercises](tools/stagecheck/README.md) for no-inference reproductions.

**Approval at desktop widths (21 December 2026).** The approval summary now separates
team size from concurrent work. An offline replay checked the two- and three-builder
proposals in Chrome from 480 to 1290 pixels and a separate non-persistent macOS
WebKit view at 775 pixels. The command stayed readable and approval stayed visible.
The locked desktop prevented direct inspection of the user's window. A 75-second
supervised exercise resumed after an interruption, reused the committed build,
completed two checks and dispatched each stand-in once. The synthetic 23-failure
case also passed with the Astra CLI stand-in enforcing read-only planning and recovery.
All offline gates passed, including 993 Python tests with 20 opt-in skips and the
same 95 tests under both Node commands. No additional live calls for the display fix.

**Single builders and team changes (21 December 2026, `4a78005a`).** Ruff, formatting, mypy and
all offline gates passed. Python passed 993 tests with 20 opt-in skips. Both Node
commands passed the same 94 tests. The conversation exercise and a separate Chrome
replay with stand-ins covered a single build, recovery, switching
to a team and editing planning without changing recovery. A private synthetic pytest
fixture started with 23 failures and 211 passes. Both an owner blocker and a plan
without an implementation target stopped after one planning call. With an authorised
target, the first merge reproduced the same 23 failures. One guided repair led to
234 passes and independent review using stand-ins. No project files were used.
The editor and interrupted-worker exercises passed. The worker resumed the repaired
commit and verified that exact revision before accepting it locally.

On this backend, an isolated read-only Max subscription check confirmed Fable 5.2
returned two disjoint assignments and the required suite-to-file mapping. It stopped
at the one-call limit before any writer (32.4 seconds, 30,703 input tokens including
cache and 3,208 output, $0.2490 API equivalent). The first local setup found a
different Python and stopped before dispatch. Use the same interpreter for discovery
and execution. Offline replay of the exact new plan with the earlier candidate,
review and repair evidence reproduced the final Git tree. Astra 6.3 selection and
the guided single-builder path were tested offline only.

**Automatic recovery verification (21 December 2026, `776b6875`).** All offline gates passed
with 971 Python tests, 20 opt-in skips and 93 tests under each Node command.
Chrome covered an owner blocker, two-way messages, recovery and acceptance with
stand-ins. In a separate subscription smoke test Fable 5.2 planned two assignments.
Both Codex builders sent peer notes. Eight tests passed, then independent review
rejected an additional input compatibility defect. Fable 5.2 replanned, one builder
repaired one file and all eight tests and fresh review passed. A separate sandbox
probe reproduced the defect and verified the repair. Seven starts took 101 seconds.
Codex declared its requested model without confirming the served identity. The
candidate stayed isolated. This single trial establishes no reliability rate.

**Team verification (21 December 2026).** A disposable two-file project started with
five failures and three passes. A subscription run with a dollar limit stopped after
planning and one builder because Codex omitted its served model. The checkpoint stayed
locked. A separate fresh subscription run used the normal four-start plan in 37.1 seconds.
Claude planned, two Codex builders overlapped and all eight sandboxed tests passed after
integration. Claude independently approved correctness and scope. Chrome accepted only
that commit, and all eight original tests passed in the clean destination. Codex model
identity and API-equivalent totals remain unconfirmed. This was a smoke test.

Ruff, formatting and mypy passed. Python passed 927 tests with 20 opt-in cases skipped.
Both Node commands passed the same 87 tests. Offline Chrome checks covered conversation,
workflows and recovery after a worker restart. In a separate browser replay with stand-ins,
the saved answer led to a new plan, two builders, review and acceptance. An extra file
outside one assignment blocked integration. Replaying the Python checks in the builders'
login shells with the interpreter from the final prompt passed both sets of four tests.

## Historical evidence

**Engineering checkpoint (20 December 2026).** Ruff and mypy passed. Python passed
873 with 20 live skips. Both Node commands passed the same 81 tests. Chrome replayed
the startup and merge requests in a disposable Git project. A diagnostic found 23
failures and 211 passes. After separate approval the candidate and accepted branch
passed 234 Python cases including HTTP on loopback, plus one Node test. A separate
scripted reviewer compared 800 years and checked scope. No live dispatch.

Independent review found two more ways a plan could fail. Local settings could hide
committed tests, and a split build could leave no independent reviewer. Tests cover
both, including acceptance of a reviewed two-part merge with stand-ins. Chrome kept
new suites through reapproval and conversion from checks to a build. Pending input
now disables approval immediately.

The complete suite exposed a race during Stop. Both cancellation orders now pass.
Tests also cover lost shutdown confirmation, stale defaults and grouped diagnostic
replay. The workflow, conversation, forced restart and Evals exercises passed.
Earlier Chrome timeouts passed on rerun with unchanged deadlines. A short supervised
run reused the committed build after interruption and completed both gates.
Real provider reliability and cost still need a separately authorised task.

**Cleanup verification (20 December 2026).** Ruff and mypy passed, Python passed 697
with 20 live skips, and both Node commands passed 71. Workflow, recovery, conversation
and Evals exercises passed with stand-ins. The first Chrome run timed out after Resume.
The unchanged timeout passed on rerun. Native window and live providers were untested.

**Consolidation.** The integration base is `7d67be53`. The interrupted Stage work was
superseded. The former control ledger, mobile interface, ring experiments and autonomous
engineering runtime are historical. Their data formats and scheduling differ from Stage.
The release retains the desktop engine with narrowly adapted verification safeguards from
`d904230e` and `444518e2`. Recovery histories remain in private backups.

- [Desktop usability](docs/USABILITY.md) at `7763dc03` used source tree `c019768d77263fc8382bc6ecb60c597f0c34b334`.
- [Earlier audit](docs/AUDIT.md) and [overnight stand-in recovery](docs/overnight-2026-12-15.json).
- Full milestone log before cleanup, including earlier native and provider checks, via
  `git show fd6ab6937db25fcd2a884997f9d7b760272965d8:HANDOFF.md`.
