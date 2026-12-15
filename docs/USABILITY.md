# Desktop usability audit · 15 December 2026

**Decision.** Keep the execution engine. Put intent recognition before the composer
changes a task or offers to start it. A person asking what happened should be able
to get an answer without configuring another build.

This is a public summary of native macOS tests at development checkpoint `7763dc03`.
The window, server version and checkout agreed. I used disposable Git projects, two
bounded live workflows and one direct Codex comparison. I reconstructed an earlier
failure in a draft without restarting it. Raw screenshots, local paths, identifiers,
transcripts and run files are excluded. See the [handoff](../HANDOFF.md) for the exact
source tree and [matrix](MATRIX.md) for broader coverage.

## What went wrong

The earlier request was to test the swarm interface. A saved team still contained an
unrelated algebra problem in its role instructions. The graph passed structural
validation. Both the first attempt and the repair received the conflicting task.
The verifier correctly rejected the answers. A fresh Swarm had a blank role. The
evidence does not establish who entered the instruction or how the draft was opened.

The problem extends beyond template reuse. Four new rooms without a project offered
the same Direct answer step for a question, workflow creation, engineering and
diagnostics. With a remembered project, a research question became a build preview.
Editing the workflow in words replaced the objective and left the repair edge intact.
These were launchable previews. No accidental start occurred during the audit.

## Six journeys

| Attempt | Observed in the installed interface | Consequence compared with direct use |
| --- | --- | --- |
| Describe a multi-part engineering job | A single answer or builder appeared. Selecting Engineering exposed the graph. Recents worked. I found a path field and no folder picker. Test discovery worked, but twice an immediate submission showed an error alongside a valid discovered command. | The user still selected the topology, decomposition and repair limits. Discovery saved typing once it finished. |
| Request three independent investigations, exchange, challenge and agreement | I selected three worker models manually. The lead split the calculations into three different jobs. Workers received no peer reports. The arithmetic was correct. The verifier rejected the missing collaboration and excessive length. Summary showed the first positive finding as the reason for failure. | Parallel dispatch worked. Independent replication and peer exchange still needed manual coordination. |
| Configure eight hours, decomposition, integration tests, review and one repair | In Continuous I set two takes, enabled sharing, inserted a merge, limited both returns and set one total cycle. Validate dismissed pending limits. I had to re-enter them, Apply and reopen to confirm 12 calls, one cycle and zero retries. | Supervision offers value. The setup required knowledge of graph mechanics. I validated this draft only. The separate eight-hour [recovery exercise](overnight-2026-12-15.json) used stand-ins. |
| Drag, connect, insert and remove | Dragging a model onto a seat worked. Moving a node and drawing an edge did not. Insert after preserved the route. Remove disconnected four steps. Undo did not restore the edge. Connect to repaired it. Nested teams displayed layer counts in the draft. | The graph caught an unreachable gate. Editing required inspector menus and manual repair. A recursive preview needs reporting lines and call bounds. |
| Ask a question during a build | A read indicator appeared under the builder. The builder had already finished. The next reviewer received the question and answered inside its verdict. | A receipt did not identify who answered. Direct conversation would make the response easier to find. |
| Find a delivered result and ask for an explanation | History search to Summary took five inputs and 2.403 seconds of automation. The branch, checks, review and diff were inspectable. An explanation-only follow-up opened another build draft. | The evidence was easier to collect than across terminals. Follow-up needed a conversation attached to the result. |

## Time saved

Both paths started with the project selected, the same seed, six failing tests
and the same request to implement a duration parser. The requested builder and
effort were identical. Codex did not attest the effective model. Direct ran first.
Both changed only the requested file, passed six tests and matched 10,030 further
cases. Both rejected an extra 5,001-digit input outside the original suite.

| Measure | Direct Codex | Controlled Engineering |
| --- | --- | --- |
| Elapsed execution | 16.960 s plus 0.073 s for separate diff and tests | 34.639 s including the gate |
| Work | Single builder | 11.117 s planning, 16.943 s building, 6.034 s review, 0.545 s other |
| Hands-on proxy | Two programmatic operations, modeled as four prepared inputs | 48 observed inputs in 17.833 s of automation |

The 48 inputs included four for the request and mode, 11 for model choices, 26 for
limits and protection, three for rechecking and four for launch and evidence. An
optional live question added three more. At 0.5–1.5 seconds per input, the extra
handling is **estimated at 22–66 seconds**. At one second per input the app would
break even if manual coordination took 44 additional seconds.

No human participants were timed. Equivalent independent review was absent from
the direct trial. One pair cannot establish time saved. In the next study, alternate
task order and match review requirements. Measure active seconds from intent to
accepted evidence, separating reading, decisions, interventions and recovery from
unattended waits. Report paired medians, completion, time lost on failures and
unintended launches. Keep failed attempts in the denominator.

## First acceptance cases

These are synthetic examples for future offline tests. They describe proposed behavior.
For every row, verify that previewing the action dispatches zero agents.

| Intent | Example | Expected before Start |
| --- | --- | --- |
| Conversation | “Why did the last check fail?” | Answer from the selected result with a link to the failing evidence. Preserve any draft. |
| Create | “Design a workflow with three independent researchers who exchange findings.” | Propose an editable graph with independent first reports, a bounded challenge, reconciliation and a verification gate. |
| Modify | “Keep the objective, remove the retry and add review.” | Show an undoable graph diff. Keep the objective and identify affected checks. |
| Engineering | “Add a parser, update the CLI, test and review it. Allow one repair.” | Propose the project, discovered commands, dependencies, models, whole-project gate and one shared repair allowance. |
| Diagnostics | “Test whether the swarm interface works.” | Open a saved team with an unrelated arithmetic instruction. Flag it, inspect local evidence first and offer a separate disposable smoke test with an explicit call ceiling. |

## Smallest implementation plan

1. **Protect intent and limits.** In [Stage](../src/agent_arena/stage/app.mjs),
   inspect `blankDraft`, `submit`, `checkDraft` and `limitsPopover`. Resolve the target
   before assigning text. Surface inherited instructions and block launch with pending
   limits. Stop a repeated conflict before retry. Cover the five cases above.
2. **Produce one editable proposal.** Reuse [recipe.py](../src/agent_arena/recipe.py)
   for project checks and workflow preparation. Use the existing [composer](../src/agent_arena/stage/composer.mjs)
   for graph edits. Validate the exact proposed version through `/api/flow/check`.
   Preserve the engine's handoffs, budget accounting, gates and supervision.
3. **Make collaboration verifiable.** [swarm.py](../src/agent_arena/swarm.py) steers
   planners away from overlap. Keep that behavior for divided work and provide a
   separate replication protocol. In [flow.py](../src/agent_arena/flow.py), review
   `_do_swarm`, `_do_verify` and the failure summary that selects `findings[0]`.
   Show the unmet requirement first. Attach answers to their actual recipients.

Run the [offline checks](../AGENTS.md) before any authorised live validation.
The live research trial failed its protocol. No verified consensus is claimed.
