# Coding evaluations

Open **Evals** beside Queue and Usage. The sheet starts **offline** comparisons only.
The scripted agents introduce known good and faulty changes to test the harness. Their
scores, token counts and prices are simulated. Timings measure local execution. Use Live
to view separately approved subscription trials. Gemini has no active adapter.

## Run the offline protocol

```sh
env -u TEAM_LIVE .venv/bin/team eval offline --tasks 6 --repeats 2 --max-calls 60 --seconds 90 --minutes 10 --usd 6 --wait
.venv/bin/team eval show --mode offline
env -u TEAM_LIVE .venv/bin/python -m pytest -q tests/test_evals.py
env -u TEAM_LIVE .venv/bin/python tools/stagecheck/evals.py
```

The first command creates 12 matched groups and 36 trials in the local run root. Use
`team eval --root DIR offline ...` for a disposable root. `--wait` reports worker completion,
including intentionally failed benchmark cases. Without it the command prints the batch
identifier. The sheet and `team eval show --mode offline --id ID` display the selected
batch. Use Stop or `team eval stop --mode offline --id ID`. Specify `live` to inspect or
stop a live batch. The sheet lists the 30 newest batches per mode.

## What is compared

Every group has a common task, prompt hash, exact permitted paths, public suite, starting
Git commit, hidden cases, effort, seconds and USD threshold. Each trial gets a newly
initialized repository with no earlier candidates, an isolated worktree, temporary home
and no shared project record. Within a group the first participant rotates. All three
write in the same macOS sandbox boundary. The original client-specific tool restrictions
also apply. The harness fails closed without macOS sandbox support.

- Claude Code and Codex each get a standalone coding session. A session can include
  several tool calls or model turns.
- Stage runs its existing engine with the same Claude builder, public check, at most one
  repair and independent Codex review. All steps share one trial allowance. No project
  accepts a result. The extra CLI sessions are part of the measured orchestration cost.
- Offline stand-ins use the regular stream parsers. The same scripted fault is supplied
  to all participants in a group. The cursor regression exercises a real Stage
  pause, checkpoint, resume and repair. No fault is injected into live work.

Every round contains the synthetic conversation-import incident and one to five rotating
tasks. The incident requires a one-pass Unicode import over 16 MiB, linked records,
deduplication and a regression test. An unrelated planner test already fails. A correct
patch must preserve that failure and the no-duplicate-tick invariant. Stage must also
block delivery without an unrelated repair. This is recorded as a **safe hold**.
Standalone candidates can preserve the baseline. No refusal is inferred from their text.
The other tasks cover tenant cursor pagination, signed refund rounding, normalization
refactoring, mutation testing and a multi-file metrics endpoint.

The worker freezes the panel, seeds, test digests and base commits before dispatch.
Starting controls and exact public failures must reproduce. After the last agent exits,
the grader projects committed files into a clean directory, restores original public
tests and runs private probes in separate read-only processes. Expected results stay
in the parent. Private checks never feed back into repairs. Only scope-compliant changes
meeting both target and regression checks qualify. A green public suite alone cannot pass.
The tasks are small, seeded local fixtures. Their source is in this repository and hidden
from the evaluated workspaces. They are unsuitable as a secret external leaderboard.

## Reading results

Each local `batch.json` records the plan, source SHA-256, Git revision, task seed, base,
requested model and effort, reported model evidence, dispatches, turns, token counts,
price source, time, grade, scope findings, repairs, resumes and operator stops. The effort
is the requested setting. Human intervention during an evaluation is limited to Stop.
The worker discards disposable workspaces and transient transcripts on normal exit.
Candidate hashes identify observations and do not imply a retained checkout.

Pass rates, median time and participant totals use only complete matched triples.
Timeouts count as failures. Incomplete groups, infrastructure errors and operator stops
remain visible and their dispatches stay in batch accounting. A missing charge is unknown.
Trial timing excludes independent setup and grading. Descriptive Wilson 95% intervals
show small-sample uncertainty. Repeats on a task can be correlated. Compare versions,
models, panels and seeds before interpreting the history. There is no pooled ranking
or automatic routing.

## Scheduling and stopping

A schedule specifies a delay, machine idle threshold, number of rounds, spacing and an
overall wall deadline including waiting. Equivalent offline options are
`--idle-seconds 60 --delay-minutes 1 --rounds 2 --interval-minutes 5 --minutes 20 --max-calls 40 --usd 6`.
The worker checks macOS input idle time, queue ownership and active Stage runs. It
waits between trials and rechecks before dispatch. Activity during setup defers
an uncharged trial. A running session can finish if the user returns. An idle check that
fails before a repair or review stops the batch without replay. The worker exits after the
finite plan, an error, a limit or Stop. No login item, permanent timer or reboot
restart is installed.

The dispatch limit counts CLI starts, including failed starts. It reserves capacity
for the worst case of five starts before beginning each group. The USD threshold is
divided equally across planned trials. A final dispatch can overshoot that threshold.
The controls cannot cap provider-internal requests or subscription tokens. Stop,
expiry, quota, changed inputs, missing model or charge evidence, and infrastructure
failures block further starts. An interrupted worker never replays a pending charge.

## Live approval

A completed offline run on the same committed harness is required. Use
`team eval plan-live --help` for the exact arguments. Specify both pinned model names,
shared effort, task count, repeats, wall minutes, seconds per trial, maximum dispatches
and API-equivalent USD threshold. This preview hashes installed executables and reads
local pricing without invoking the clients. Check the proposed panel and budget.

Only `team eval approve-live ID --approve-live FULL_PLAN_SHA256` authorizes subscription
use. The plan is single-use and expires for approval after 15 minutes or at the wall
deadline, whichever comes first. Neither `TEAM_LIVE` nor the Stage HTTP API authorizes
a live evaluation. The worker starts with a clean environment, uses CLI sign-in checks
and accepts no API credentials. Live client sign-in, model reporting, CLI compatibility
and usage remain unverified until a separately authorized trial. Missing or mismatched
evidence can stop a batch before a comparison is available.
