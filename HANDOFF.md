# Agent Workflow Orchestrator handoff

## Start here · 15 December 2026

**Status.** The execution backend works. The installed interface still makes the user
design the workflow. The [native usability audit](docs/USABILITY.md) covers six journeys
and a direct Codex comparison. No routing or interface changes have been implemented
since that audit. No new live calls or restart are needed to read this handoff.

**Where to work.** Read [AGENTS.md](AGENTS.md) first. Use the [matrix](docs/MATRIX.md)
for per-capability evidence. The public desktop branch is `publish/one-desktop-app`.
It is a snapshot based on `765904e2`. GitHub's `main` is the earlier codebase. The
original `feat/one-desktop-app` history stays local because it contains private run
references. Do not publish that history or merge it into the public snapshot.
Development hashes below identify local checkpoints and may not resolve on GitHub.

**How to verify the source.** The installed build checked before the audit showed
`7763dc03`. The documentation update has a different commit ID. These Git tree IDs
identify the code and tests independently of the commit history.

| Command | Audited tree |
| --- | --- |
| `git rev-parse HEAD:src` | `c019768d77263fc8382bc6ecb60c597f0c34b334` |
| `git rev-parse HEAD:tests` | `9c39dc63f027323701c5fb630a37f04109e5e98b` |

**Publication checks.** On macOS with Python 3.13 and Node 26, Ruff, formatting,
mypy, 32 JavaScript tests and 317 Python tests passed. All 18 live tests were
skipped. The [offline Stage exercise](tools/stagecheck/README.md) passed with
stand-ins, including a budget stop followed by resume, nested teams and a supervised
build. Earlier live evidence is recorded separately below.

**Next work if requested.** Route conversation, creation, modification, engineering
and diagnostics before replacing the objective. Start with a diagnostic request on a
saved workflow containing a conflicting role. Require zero unintended dispatches,
preserve the objective and show the conflicting instruction. Then protect pending
limits. See [the five routing cases](docs/USABILITY.md#first-acceptance-cases).
Retain the current engine, validation, isolated builds, review, budgets and recovery.

**Success metric.** Compare human active time through accepted evidence at equal
verification quality. The controlled build took 48 interface inputs. A direct run
used two programmatic operations. No human-time advantage was established. The
audit separates measured times from estimates and lists the missing comparison.

## Integration evidence · 15 December 2026

### Delivered and verified

The installed app passed a real Claude–Codex engineering workflow through Stage.
A separate eight-hour local test passed after a worker crash. The implementation
is `a90576a1` on the original development branch. Later commits add verification tools
and evidence. For an app freshly started from the current checkout, compare the header with
`git rev-parse --short=8 HEAD` and `/api/version` with `version.implementation_stamp()`.
The verified Python SHA-256 is `a0c1a67eb7621bcc433383d90054eacbe4659b7bdb7675d324a011e40da6d95d`.

1. After checking the application, queue and event locks were idle, reopened the installed
   macOS app. Its native process owned the new API 3 server through a direct child.
   The server and worker matched the clean checkout and Python source hash.
2. The normal `~/.team/runs/_models.json` did not yet exist. Startup discovered 17 Claude
   and 9 Codex entries without probing. Only Haiku and `gpt-6.1-sol` were selected for
   explicit checks. Both answered, and the private cache contained both results.
3. Used the actual Stage page from that installed backend in a separate headless browser.
   The native window was not driven directly. Added a second command and a failure edge
   in the composer. Saved and reloaded the six-step graph with protected acceptance files,
   a six-minute deadline, five agent calls, one at a time, and no automatic retries.
4. Both commands failed on the disposable project's starting commit. Claude Haiku planned,
   Codex changed only `duration.py`, both commands passed, Claude independently approved
   and delivery passed. All three agent steps received the shared project decision.
   A separate supervisor, worker and idle-sleep assertion were observed. Stage showed the
   revision, gate outcomes, independent review and the record in Summary.
5. Replayed the failing base and successful result from two Git archives. Five unit tests,
   the round-trip check and 100,000 further comparisons with `datetime.timedelta` passed
   on the result. The base branch stayed clean and the result remains on its local branch.

The demonstration took 34.1 seconds. Three agent dispatches produced five usage records,
80,020 input tokens and 2,858 output tokens. Claude reported `claude-haiku-5-5`. Codex
reported no effective identity for the requested `gpt-6.1-sol`. The total USD equivalent
correctly remained unknown. The installed preview rejected this model under a USD limit.
The actual demonstration used time and call limits, without a USD cap. It used subscription
CLIs with Claude extra usage disabled. The Codex credit balance was unchanged across the run.
Local run identifiers and project paths stay out of Git.

### Eight-hour recovery test

`tools/stagecheck/endurance.py --seconds 28800` ran from 23:36:54 to 07:37:02 UTC
on `08f22895` with the same Python hash. It closed its disposable serving process
and interrupted the test worker during the first check after the build had committed.
The replacement reused that commit and repeated the interrupted command. All 16
sandboxed checks passed, the 68 events were contiguous and a fresh server read back
the successful result. Plan, build and review each ran once. The elapsed time was
28,808.5 seconds. [Recorded output](docs/overnight-2026-12-15.json).

This tested real macOS processes and Git with local stand-ins. No provider calls
were made during the endurance test. It does not measure overnight model reliability
or provider availability. The live provider and installed demonstrations above cover
shorter runs.

### What was integrated

- Keep the `2467be0` workflow engine, dependency validation, accepted-commit handoffs,
  stale-gate checks, Stage and the interoperable context implementation. It already runs
  test-gated builds on isolated branches. It avoids a second server and a second run format.
- `refactor/desktop-swarm` at `9a10da8` documented a durable graph, bounded repairs
  and recovery experiments. Replayed 13 graph tests. Adapted its dispatch claims, frozen
  rates and revision capture to this engine's existing exclusive run lock and `state.json`.
- `origin/recovery/2026-12-12-history-101140` at `d904230e` supplied worker supervision
  and idle-sleep handling. Replayed 22 graph and detached tests. Both histories are
  preserved. Their separate remote and multi-repository controllers remain on those refs.
- Stage composes, validates, saves, reloads, starts and resumes actual workflows.
  The six modes use the same backend. Nested swarms reuse the recursive planner and
  synthesis in `swarm.py`. They share the workflow's call, time and concurrency limits.
- Continuous and opt-in supervised runs started by the application can outlive the window.
  A running supervisor can replace an unexpectedly lost worker twice within its original
  deadline. It respects STOP, quota pauses, ownership changes and recorded outcomes.
  Forced sleep suspends execution. After reboot or loss of the supervisor use Resume.
  `team flow` by itself remains a foreground command.
- Under `limits.usd`, unknown rates prevent dispatch. Attempts reserve a slot on disk.
  Missing, ambiguous or interrupted cost accounting stops the run across resume. Dispatch
  is serial under this limit. Claude also receives the remaining USD limit. A single
  in-flight call can exceed the limit. API equivalents and plan allowances are distinct.
- The header shows the server revision at startup. `/api/version` includes the Python
  source hash. The worker records its own stamp on start and resume. Discovery uses the
  installed catalogues. Only explicit probes consume model calls. A requested model
  can remain unconfirmed when the tool omits the effective identity.

### Verification

- Host suite on macOS, `.venv/bin/python -m pytest -q --tb=short`, 317 passed and 18
  gated live tests skipped. Ruff check and format passed. Mypy passed on 34 modules.
  Node passed 32 tests. The outer shell sandbox lacks process identity and nested sandbox
  support. A targeted checkpoint case failed there and all 58 targeted cases passed
  on the host with automatic review.
- `tools/stagecheck/workflows.py` passed against a disposable app home in headless
  Chrome. Stand-ins exercised Custom save and reload, a call-limit stop and same-run
  resume, an 11-call nested swarm and a supervised build. The builder changed a protected
  test. Its original contents were restored and passed. The original checkout stayed clean.
- All 18 opt-in tests in `tests/test_live.py` passed across separate real-provider runs
  during integration. The 15-case group included parallel engineering, failed checks,
  review and interruption recovery. Two more tests covered a supervised three-level
  swarm after its serving process exited, and a Claude USD limit plus pre-dispatch
  refusal of an unpriced Codex step. The remaining test was the context comparison
  below. Later hardening and UI edits were checked offline.

### Shared context

Both real tools used the shared MCP record. Codex read a repository `AGENTS.md` without
a tool call. Claude needed the engine to supply it. Private records are excluded from
MCP and exports. Use Limits to select relevant records, all shareable records or none.
The summary counts context prepared per step. It excludes tool lookups and extra retries.

The previously unfinished live engineering comparison passed. Both comparison runs
started at the same Git revision from byte-identical copies of the seed store. Requested
models were Haiku and `gpt-6.1-sol`.

| Trial | Context chars | Repeated chars | Read tokens | Written tokens | Model calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Seed | 0 | 0 | 199769 | 5070 | 8 |
| All | 11224 | 7914 | 190518 | 4867 | 6 |
| Selective | 10076 | 7065 | 244290 | 4613 | 7 |

Selective delivery sent less text and used more input tokens in this single trial.
It establishes interoperability. It cannot establish plan savings or explain an exact
weekly allowance percentage.

### Operating limits

The previous workers finished and their work is included. Machine-specific settings
and backups remain local. Keep repository isolation and check current permission
and provider limits before each live exercise.

Remaining limits include natural-language graph generation, changing graph topology
mid-run, automatic recovery after a reboot, multi-repository or remote supervision in
this app, and guaranteed provider-side dollar ceilings. No build needs to be relaunched.
The existing proof can be reviewed locally without repeating any live calls.
