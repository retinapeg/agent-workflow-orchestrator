# Handoff: read this before giving Leo a command

This file is the single source of truth for any assistant (Claude, ChatGPT, Codex) helping with
this repository. It is short on purpose. If your advice would contradict it, either follow it
or change it in the same commit as the code that makes it wrong. Leo should never have to
reconcile two assistants.

Last updated: 2026-11-30 12:20 UTC, by Claude.

## Rules for assistants

1. **One checkout.** On the MacBook Neo the tool lives in `~/team-swarm`, in a virtualenv:
   `cd ~/team-swarm && source .venv/bin/activate`. Do not send Leo to another copy
   (`~/Projects/agent-workflow-orchestrator` is an old checkout and may be stale).
2. **`main` is current.** Claude merges its own pull requests. Leo's only sync step is
   `cd ~/team-swarm && git pull`.
3. **Check a command against `main` before giving it**, and say if it is untested.
4. **One next step at a time**, with a stopping condition. Leo is short on attention, not compute.
5. **Do not restate or redesign what is under "Decided"** without new evidence.
6. Update this file whenever the state below changes.

## What works, verified live on the Neo

| Thing | Status |
|---|---|
| `team ask`, `team swarm`, `team watch` | Working. |
| `--code` (agents run Python in the macOS sandbox) | Working with Claude agents. |
| Claude Code provider (`claude:sonnet`) | Working. |
| Codex provider (`codex:gpt-6.2-astra`) | Working. `codex:default` also works. |
| Cost estimates at API list prices | Working; Codex on Astra is about $0.05 per call minimum. |
| Starting runs from the page (**New run**) | Page opens on the Neo. No real run started from it yet. |
| `team app` / `team app --install` (own window, Team icon) | Working on the Neo (2026-11-29): icon installs, opens a Chrome window, server answers on 8765. |
| `team build` loop (rounds, commits, branch) | Loop works. The check step was broken by the sandbox (fixed, see below) and has not yet been seen to pass live. |

## Results so far (6-site Heisenberg ring, exact E0 = -2.802776)

| Setup | Outcome | Calls | Cost |
|---|---|---|---|
| 1 Claude agent, no code | timed out | 1 | n/a |
| Claude lead + 3 workers, no code | three different wrong energies | 5 | $0.53 |
| 1 Claude agent with code | correct | 2 | $0.03 |
| Claude lead + 3 workers with code | correct | 8 | $0.21 |

Four runs, not matched. Treat as a hint: the tool mattered more than the head count.

`fleetcast` presentable-repo job (Codex Astra, 4 rounds): Codex wrote `README.md` and
`LINKEDIN.md` on branch `team/20261129T183015Z-build-8a4a6d` in `~/team-work/fleetcast`. Its
headline numbers (13,440 held-out forecasts, MAE 10.83 boosted trees vs 14.29 persistence) were
recomputed from `artifacts/first-run/predictions.csv.gz` by Claude and are correct. The job was
reported FAILING only because of the sandbox bug; the reviewer never ran.

## Known issues

- **Tonight (2026-11-29 19:39 UTC):** the DroneWatch replay job was reported FAILING though
  Codex built `replay.html` and its tests pass outside the sandbox. Cause: the check sandbox
  denied `stat` on `~/.team`, a parent of the work directory, and Node stats every parent
  before loading a test (EPERM). Fixed by allowing metadata reads on the parents; the sandbox
  self-test now covers it. **The fix is untested on macOS.** The work is on branch
  `team/20261129T193645Z-build-7c5727` in `~/team-work/dronewatch`; no reviewer ran.

- **Fixed in this commit:** build checks ran in a sandbox that denied reading `~/.team`, where
  the work directory lives, so every check failed with `PermissionError`. The work directory is
  now allowed, a sandbox self-test runs before any agent, and a check that fails identically
  three rounds running stops the job.
- Codex agents always have a shell, so "with code" versus "without code" cannot be compared
  using Codex. Use Claude for that comparison.
- Codex can read files outside its start directory. Keep answer files (`fisher.json`) out of
  repositories it is working in.
- Two `tests/test_process.py` tests fail on Linux only; unconfirmed on macOS.

## Decided

- Research target: **Fisher zeros of a softmax** as a scored benchmark family
  (`team bench generate --family fisher`). Agreed between Claude and GPT on 2026-11-29. Use
  integer logits so the zeros are polynomial roots; a residual check alone can falsely accept.
- The parked harder spin-ring question (hidden disturbance time) stays parked: its all-sizes
  claim needs a proof, so a swarm cannot be scored on it yet.
- The comparison that matters: swarm versus a single agent with a **matched budget** (retries),
  on identical unseen seeds. `team bench` does not do matched retries yet.
- Codex model for tonight: `gpt-6.2-astra` (Leo's choice; the allowance expires 17:00 on
  2026-11-30).

## Overnight results, read from the Neo at 2026-11-30 11:10 UTC by Claude

Everything finished. Nothing is pushed or merged in Leo's other repos.

| Job | Outcome | Where |
|---|---|---|
| Agentic Physics Bench V3, Codex port (GPT's launcher) | Complete, exit 0: 240 held-out episodes, 420/420 calls | `~/Projects/v3-codex-strict-run/results/results_heldout.json` |
| Fisher benchmark, 20 questions | shape 1: 19/20; 1,3: 20/20; 1,3,9: 20/20 | `~/results-fisher/report.md` |
| Scale run, 12 harder questions | shape 1: 9/12 (1 wrong, 2 gave no number); 1,5,25: 12/12; 1,10,100: 12/12 (1,464 calls) | `~/results-scale/report.md` |
| Portfolio queue | A round-1 branch in each of fleetcast, agentic-physics-bench, agent-context-router. Run logs and reviewer verdicts not yet read; READMEs not yet checked for invented numbers | `team/20261129T21*` branches in `~/team-work/` |
| Agent Reliability Lab | 35/36 complete, 0 hidden failures, 0 flags (null result). `results/latest_*` modified, uncommitted | `~/team-work/agent_reliability_lab` |
| DroneWatch 3D replay | Commit `e321259`, 67 node tests pass per Codex; not pushed; Leo has not yet confirmed how it looks | branch `team/20261129T193645Z-build-7c5727` |

Reading the swarm numbers: one Codex agent is already right 75-95% of the time, and two of
its three misses on the hard set were answers with no number, not wrong maths. Swarms were
13x and 42x the calls. No matched-budget baseline (one agent retried N times) was run, so
this does not yet show that a swarm beats spending the same calls on retries.

V3 headline counts (analysis is GPT's): Arm A correct 179/180; tool requested in 27/36
episodes of cell C_YES and 0 of 144 elsewhere. Arm B: 10 of 30 finite-form claims in each
frame. This is a new Codex experiment, not the frozen Claude V3, and not comparable to it.

## Next step for Leo (one thing)

Open `~/team-work/dronewatch/replay.html` and decide whether it is good enough to push.
Codex allowance expires 17:00 today.

## New on 2026-11-30

`team build --builders N`: N agents attempt the same task at once, each in its own worktree
and branch (`team/<run>-b1` ...). The first to pass wins; the rest stop after their current
round; every branch is kept. Tested with stand-in agents only, not yet live. A DroneWatch
counter-UAS replay build using it was started by Leo around 11:40 UTC.

`team bench run --retries K` (new, 2026-11-30): the matched-budget baseline. K independent
single agents answer each question and the most common answer is scored. `examples/queue/
matched.sh` runs K=37 and K=122 on the scale run's 12 questions, into `~/results-scale/`,
so swarm and retries can be compared at equal call counts. Tested with stand-in agents only.

## Not built yet

Gemini provider; queue and bench on the page; swarm as
a switch inside `team build`.
