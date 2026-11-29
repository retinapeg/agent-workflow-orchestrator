# Handoff: read this before giving Leo a command

This file is the single source of truth for any assistant (Claude, ChatGPT, Codex) helping with
this repository. It is short on purpose. If your advice would contradict it, either follow it
or change it in the same commit as the code that makes it wrong. Leo should never have to
reconcile two assistants.

Last updated: 2026-11-29 20:50 UTC, by Claude.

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

## Next step for Leo (one thing)

Tonight's Codex work follows the priorities GPT set on 2026-11-29 (DroneWatch 3D replay, then
Agent Reliability Lab), with the Fisher benchmark last. It is one command, in Terminal:

```bash
cd ~/team-swarm && source .venv/bin/activate && git pull && caffeinate -i sh examples/queue/tonight.sh
```

It clones `dronewatch` and `agent_reliability_lab` into `~/team-work` if missing, then runs:

1. `team queue examples/queue/tonight.toml`: Codex builds `replay.html` in DroneWatch until
   the node tests pass (including scrub-equals-play), then Claude reviews.
2. The lab's own `cross_review_v2_codex.json` run (12 tasks, 3 repetitions, as configured) and
   its analysis.
3. `team bench` on 20 Fisher-zeros questions at shapes 1, 1,3 and 1,3,9.

Each step runs even if the one before fails; the last lines of the output list each step as
PASSED or FAILED. Steps run one at a time. To include another job (for example GPT's Agentic
Physics Bench V3 launcher) without it competing for the allowance, pass its command as an
argument: `sh examples/queue/tonight.sh 'COMMAND'`; it runs after the lab and before the
benchmark. Do not start a second Codex job in another terminal while this runs.
Steps 1 and 2 also use Claude (reviewer). Prefix the command with `CODEX_ONLY=1` to use no
Claude: the replay then has no reviewer and the lab is skipped.
Everything is logged to `~/tonight.log`. Nothing
is pushed or merged. **Untested live:** `team queue` passing end to end, the lab's Codex run
with today's Codex CLI, and `team bench`. In the morning, give `~/tonight.log` to an assistant.

Gravity Gauntlet (Daytona compute) is not in tonight's run. Agentic Physics Bench V3: Leo has
approved it and GPT is preparing its launcher; run it through the argument above.

## Not built yet

Matched-retry baseline in `team bench`; Gemini provider; queue and bench on the page; swarm as
a switch inside `team build`.
