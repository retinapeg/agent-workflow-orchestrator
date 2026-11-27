# Desktop swarm status

27 November 2026 · local branch `refactor/desktop-swarm` · development baseline `0f0b05e`. Use this file to resume work on the desktop system. [October run notes](docs/HISTORICAL_STATE_2026-10.md) · [October Autobuild receipts](BUILD_STATE.md)

## Current entry point

Run `.venv/bin/team swarm doctor`. The [README example](README.md#run-the-offline-example) exercises two independent workers, a join and a verified repair. The desktop path uses the Python standard library. Node, FastAPI, pairing, launchd and a network listener are unnecessary for this path. The Finder launcher now opens terminal preflight. A completed adaptive fixture is available in the default local ledger. Inspect it with `.venv/bin/team swarm events swarm_ec08f1ed6c3a42ff`. It reached the public answer in five scripted calls.

## Baseline and scope

The checkout began clean on `main` at `0f0b05e`, matching its local `origin/main` tracking ref. The Mac reports arm64, six logical CPUs, 8 GiB physical memory and approximately 287 GiB free at initial inspection. The checkout had no local virtual environment or active control database. The baseline host suite passed all 416 tests. In the restricted process sandbox six legacy host-dependent tests failed. The host verification used an archive of the baseline commit and the repository's declared dependencies.

| Existing area | Desktop decision |
| --- | --- |
| `control/store.py`, `engine.py`, `worker.py`, `process.py` | Share SQLite transactions, command replay, events, scheduler ownership, secret redaction and process-group cancellation. Text graphs have their own task contract. Git engineering jobs retain enrolled paths, staging, frozen checks, independent reviews and integration gates. [Terminal build bridge](docs/SWARM_CODING.md) |
| `providers/`, `pricing.py`, `ledger.py`, `audit.py` | Retain the existing adapters, accounting and historical experiments. The text path isolates CLI context and validates responses. Price a call only when a dated local table and observed model/usage support it. |
| `web/`, pairing, service worker, dictation, mobile API and acquisition demo | Retired from the default launch and install path. Historical sources, tests, approvals and experimental evidence stay reproducible. Frontend deletion would still break legacy consumers. |

## Implemented on the Neo

- A foreground coordinator with a home-wide exclusive lock atomically leases work from its SQLite ledger. Each attempt records its identity, provider, model settings, role, parents, machine, prompt and response. Only matching live leases can update the graph. Export includes predecessor references, check receipts, timings, usage and failures.
- Independent branches, joins, optional critics, checked subtask proposals, depth and call caps, public-check refinement and selection of a previously verified branch. Adaptive submission tries one worker first and dispatches alternatives on a failed or missing public check. A run without a checker ends in human review. Export preserves the normalized wire evidence. Opt-in worker-local native traces retain bounded inference streams and identify any redacted or omitted bytes. Solver prompts omit the checker digest.
- Pause, resume, task cancellation, provider reassignment, global stop, heartbeat monitoring, quarantine after uncertain delivery, bounded retries and provider cooldowns. Default ceilings are six simultaneous attempts, three per machine, two per provider, three refinement rounds and sixteen invocations per run. A provider quota refusal pauses work until its allowance reset is confirmed.
- One scoped stdio job per guardian. Local subprocesses and private, host-verified SSH use the same envelope. The remote protocol transfers task data and fenced results. SQLite stays on the coordinator. [Worker guide](docs/SWARM_WORKERS.md)

## Verification and limits

Full offline host suite: **490 passed** in 166.94 seconds, with one FastAPI test-client deprecation warning. The baseline was 416 passes. The first expanded full-suite run exposed a test fixture whose directory permissions depended on the process umask. Making the fixture permissions explicit fixed it. Ruff passed on `src`, `tests` and `scripts`. Repository-wide Ruff still reports the same two baseline line-length findings in `tasks/overnight_checks.py`. Targeted strict mypy passed on all six swarm coordinator, transport, CLI and provider modules.

| Gate | Evidence on this branch |
| --- | --- |
| Locally authenticated provider | Codex CLI 0.171.0 returned the exact answer `42` in a single text-task smoke. The CLI reported 9,594 input and 23 output tokens. Its model ID and cash cost were unreported. An earlier parse failure is retained. Its usage is unknown. This was an adapter call before the persistent no-overage admission check. [Receipts](experiments/desktop-smoke/) |
| Independent providers | Claude Code 2.1.323 and Codex both report subscription login. New calls require worker-local confirmation that paid fallthrough is disabled. Gemini CLI is absent on the Neo. Its response parser is fixture-tested. Individual Google AI subscriptions no longer give access to this CLI. [Provider decision and sources](docs/DESKTOP_SWARM_ADR.md) |
| Concurrent branches, fan-in and bounded repair | Four preregistered scripted fixture runs retained every assigned arm and all 12 calls. Both zero-repair arms failed the public check. Both one-repair arms passed. Two-worker arms reached two overlapping attempt leases. A separate offline Terminal test routed fake Claude and Codex binaries through two independent solvers, a cross-provider critic and a join. These are infrastructure results. [Manifest](experiments/desktop-offline/manifest.json) · [Results](experiments/desktop-offline/summary.json) · [Repeat on committed source](experiments/desktop-offline/confirmation.json) |
| Emergency stop and recovery | Integration tests exercise real local subprocesses, cancellation, SIGINT/resume and exclusive ownership. A separate SIGKILL trial interrupted the second branch. The first branch stayed complete and the second retried after the real lease expired. [Recovery receipt](experiments/desktop-offline/recovery.json) |
| Air dispatch and simultaneous two-host execution | Deferred by Leo. The host-key-verifying command and framed transport have local tests. Air enrollment, sleep/reconnection and two-host overlap remain undemonstrated. A missing acknowledgement can mean a provider call consumed quota even if no result reached the database. |
| Scientific benchmark | A–J arms, denominator, blinding, matched-compute conditions and stopping rules are [preregistered](docs/SWARM_EVALUATION.md). No held-out physics scores. A new candidate-grading interface and a sealed reproducible release are prerequisites. Call and wall-time ceilings are enforceable. Provider-reported token counts are observations, not hard token reservations. |

The four-arm repeat at `95acfa7` reproduced all four outcomes. Its [archive](experiments/desktop-offline/confirmation.zip) includes the exported graphs, independent check receipts, and exact worker-native stdout/stderr for every attempt. The two-worker repair run is stored locally as `swarm_90e450bb70a7096e`. Billing remained unknown and all four repeat runs used the offline fixture.

**Next action.** Inspect the two-worker run with `.venv/bin/team swarm events swarm_90e450bb70a7096e`. Leo selected offline verification while account overage settings remain unknown and deferred Air setup. A live heterogeneous trial and the held-out physics experiment remain pending. [Architecture and research](docs/DESKTOP_SWARM_ADR.md)
