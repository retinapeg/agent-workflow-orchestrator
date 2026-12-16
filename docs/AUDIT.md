# Stage audit · 16 December 2026

**Review `gemini/stage` at [`8ceb07cb`](https://github.com/retinapeg/agent-workflow-orchestrator/tree/8ceb07cbad64d394b1124a478185dff44a3262ec).**
The publication commit above it changes Markdown only. GitHub opens an older application on `main`.
[Download the exact source archive](https://github.com/retinapeg/agent-workflow-orchestrator/archive/8ceb07cbad64d394b1124a478185dff44a3262ec.zip) if Git history is unavailable.
The name Gemini identifies this development branch. The desktop product targets Claude Code and Codex.

## Brief for a reviewing agent

> Audit the path from a natural-language request to a verified result. Can a user inspect,
> change and supervise the right work without unintended launches, lost safeguards or extra
> spending? Trace a request through Stage and the engine. Try to falsify the claims below.
> Give severity, file and line, a minimal reproduction, user impact and the smallest corrective
> test for each finding. Separate observed behavior from inference. Keep the review read-only,
> offline and free of provider calls. Use disposable fixtures. Do not install the desktop app.

Read [project rules](../AGENTS.md), [handoff](../HANDOFF.md) and [capability matrix](MATRIX.md).
[Six native journeys](USABILITY.md) cover the older desktop at `7763dc03`. For each journey,
compare active human time with using a CLI directly. Keep waiting time, UI inputs and provider
calls separate. Report unmeasured time as unknown. The newer input counts in the handoff
come from automation and cannot establish minutes saved.

## Which code to compare

| Revision | Purpose |
| --- | --- |
| [`c60a3737`](https://github.com/retinapeg/agent-workflow-orchestrator/tree/c60a3737038db0f54fff483739d8b8ff1ce74e11) | Shared public desktop baseline on `publish/one-desktop-app`. |
| [`e5d56dc0`](https://github.com/retinapeg/agent-workflow-orchestrator/commit/e5d56dc0041d6ad82cb09de84162bac85e911473) | Interrupted 15 December snapshot on `checkpoint/gemini-stage-20261215-1450`. All 15 recovered files, +3,753 / −128. Historical evidence only. |
| [`8ceb07cb`](https://github.com/retinapeg/agent-workflow-orchestrator/compare/c60a3737038db0f54fff483739d8b8ff1ce74e11...8ceb07cbad64d394b1124a478185dff44a3262ec) | Review target. Five commits after the baseline. The full comparison includes removed generated HTML. Focus on the 27 changed files in `src` and `tests` first. |

The recovery commit and the current implementation diverged from the baseline. A three-dot
comparison between them would miss the recovered changes. Use two explicit endpoints in a
disposable clone. Skip the Git commands when reading an archive.

```bash
git fetch origin gemini/stage checkpoint/gemini-stage-20261215-1450 publish/one-desktop-app
git log --reverse --oneline c60a3737..8ceb07cb
git diff --stat c60a3737 8ceb07cb -- src tests
git diff e5d56dc0 8ceb07cb -- src tests
git rev-parse 8ceb07cb:src 8ceb07cb:tests
```

Expected source tree `3b9a534ca704f9298a046c15be4993d9b6d2b54f` and tests tree
`53107d43987c1406fe77048cc400677b6c666be2`. Use [the design rebuild notes](../design/directions/README.md)
to distinguish generated previews from the retired `watch.html` interface.

## Follow the request

| Question | Implementation and evidence |
| --- | --- |
| Does a diagnostic stay local? Can an old objective leak into a new draft? | [Stage controller](../src/agent_arena/stage/app.mjs) → [HTTP routes](../src/agent_arena/watch.py) → [`resolve`, role checks and graph edits](../src/agent_arena/intent.py). Compare [intent cases](../tests/test_intent_safety.py). |
| Does the graph the user approved actually run? | [Composer](../src/agent_arena/stage/composer.mjs), [workflow validation](../src/agent_arena/workflow.py), [launch and resume](../src/agent_arena/launch.py), [queue](../src/agent_arena/jobs.py). Trace stale revisions, moved repository heads, pending limits and undo through [editor tests](../tests/js/composer.test.mjs). |
| Are independent findings frozen before challenge? | [Swarm](../src/agent_arena/swarm.py) and [protocol tests](../tests/test_swarm.py). Check report digests, peer visibility, omitted challenges, dissent and nested call accounting. |
| What can stop a run or invalidate a pass? | [Dispatch and gates](../src/agent_arena/flow.py), [verdicts](../src/agent_arena/verdicts.py), [supervisor](../src/agent_arena/detached.py). Follow candidate revisions, missing work, notes, stop/resume and reviewer identity in [engine tests](../tests/test_flow.py). |
| What does a spending limit guarantee? | [Budget tests](../tests/test_flow_limits.py) cover unknown charges and retries. [Lines 416–417](../tests/test_flow_limits.py#L416-L417) explicitly expect four simulated calls totaling `$6` against a `$5` limit. The next call stops. This is a dispatch check and leaves in-flight overrun possible. |

## Reproduced on the review target

The table describes direct calls to `intent.resolve` using fixture model names on 16 December.
Each observation ends before launch.

| Request | Observed result |
| --- | --- |
| “Test whether the swarm interface works.” | `diagnostics` with or without a remembered project. |
| “Test the swarm interface.” | `task` in both cases. A small wording change alters what the user is being asked to run. |
| “Ask three models to investigate independently, exchange findings and agree on what to do.” | `task` in both cases. Check whether the subsequent proposal provides the requested independent protocol. |
| “Keep the objective. Do not remove the review.” | The proposed graph lost its review node and one of its two failure edges. |
| “Do not remove the retry.” | Both failure edges disappeared. |
| “Set the call limit to 3.” | The proposal retained seven calls. |

Each edit starts from the same fresh graph. After the [development setup](../README.md#install),
run the following from the repository root. The output shows intent pairs, then node kinds,
failure-edge count and call limit.

```bash
env -u TEAM_LIVE .venv/bin/python -B - <<'PY'
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_arena import flow, intent, registry
from tests.test_intent_safety import sample_repo

with TemporaryDirectory(dir=".venv") as temp, \
     patch.object(flow, "run_agent", side_effect=AssertionError("dispatch")), \
     patch.object(registry, "refresh", side_effect=AssertionError("probe")):
    folder = Path(temp).resolve()
    repo = sample_repo.__wrapped__(folder)
    root = folder / "runs"
    root.mkdir()

    def ask(text, spec=None, remembered=True):
        draft = {"repo": str(repo) if remembered else "", "repo_explicit": False, "text": ""}
        if spec:
            draft.update(text=spec["task"], flow={"spec": deepcopy(spec), "mode": "custom"})
        return intent.resolve(root, {"text": text, "room": {"kind": "draft"},
                                     "draft": draft, "models": ["codex:fixture", "claude:fixture"]})

    for text in ("Test whether the swarm interface works.", "Test the swarm interface.",
                 "Ask three models to investigate independently, exchange findings and agree on what to do."):
        print(text, [ask(text, remembered=r)["intent"] for r in (False, True)])

    initial = ask("Add a parser, update the CLI, test and review it. Allow one repair.")["spec"]
    for text in ("", "Keep the objective. Do not remove the review.",
                 "Do not remove the retry.", "Set the call limit to 3."):
        graph = ask(text, initial)["spec"] if text else initial
        print(text or "Original", [node["kind"] for node in graph["nodes"]],
              sum(edge.get("when") == "fail" for edge in graph["edges"]),
              graph["limits"]["calls"])
PY
```

## Verification boundaries

The [offline gates](../AGENTS.md#verification-gates) ran on `8ceb07cb` using macOS,
Python 3.13.15 and Node 26.8.2. `TEAM_LIVE` was unset.

| Check | Publication run |
| --- | --- |
| Ruff and mypy | Lint passed, 68 files already formatted, 36 source files type-checked. |
| Node | 41 passed with both directory and explicit file discovery. The two commands cover the same tests. |
| Python | 329 passed, 20 skipped in 162.90 seconds on rerun. |
| [Headless Stage](../tools/stagecheck/README.md) | Passed on retry using disposable CLI stand-ins. Covered save, resume, nested swarm and a supervised build. |

In the first isolated run, hiding both CLI names broke three discovery-dependent tests,
two process tests missed a child readiness deadline and the browser exercise failed.
The rerun used a fresh temporary home and temporary `claude` and `codex` entries on `PATH`
pointing to `/usr/bin/false`. This satisfied presence checks without access to provider tools.
The browser exercise supplies its own scripted CLIs. The timing failures did not recur.
No source or test files were changed between attempts.

The interrupted snapshot had two failing intent cases, 34 lint findings and 38 type errors.
The earlier “Explain what failed in the previous test run” failure now has passing coverage
with and without a remembered project. The old implementation also treated independent
research as divided work. The current [protocol tests](../tests/test_swarm.py) check the new
freeze and challenge path. Review the current implementation on its own evidence.

The [live tests](../tests/test_live.py) require separate authorization. Native window behavior,
real cross-provider results for this revision and active human time savings remain unverified.
