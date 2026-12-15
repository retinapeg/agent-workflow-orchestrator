# What was asked for, and where it stands

Update a row in the same commit as the code that changes it. Each row covers one
requirement. Status refers to the behavior in that row.

- **done** requires real execution or an observed result in the installed app.
- **partial** means some behavior is missing or has only been exercised with stand-ins.
- **missing** means the requested outcome is absent or has yet to be demonstrated.

Last updated 15 December 2026. See [HANDOFF.md](../HANDOFF.md) for verification,
[the native audit](USABILITY.md) for six installed journeys and
[the live suite](../tests/test_live.py) for opt-in provider coverage.
For intent routing and interaction gaps start with rows 6, 14–18, 31, 45 and 67–70.

| # | Asked for | State | Evidence, or what is missing |
|---|---|---|---|
| | **The seven fundamentals** | | |
| 1 | Provider adapters and stream parsing | done | `test_a_question_that_invites_a_search_gets_an_answer_not_tool_markup` (both tools); `agents.py`, `streams.py` |
| 2 | Model discovery and effective model ids | partial | `registry.py` reads the local catalogues and records selected probes in `_models.json`. Effective model identity is shown only where the provider reports it. Codex can leave that unknown. |
| 3 | Tool execution and results | done | Questions get read tools (test above; reading is not confined to their folder); a Claude builder runs commands in a sandbox (`test_a_claude_builder_can_run_the_tests_it_is_judged_by_and_cannot_write_outside`); a written-out tool call is an error (`UNRUN_TOOL_CALL`) |
| 4 | Persistent conversations | partial | Questions continue in their original session. An explanation requested after a build produced a fresh build draft. Swarm follow-up is also missing. |
| 5 | Accurate execution and completion states | done | The engine distinguishes passed, unverified, failed, stopped and out of budget. See `test_an_answer_is_called_verified_only_after_a_verifier_has_passed_it`. Failure explanations have a separate limitation in row 31. |
| 6 | Intelligent task routing | missing | Four different intentions in fresh rooms proposed Direct. A selected repository switched research into a build preview. See [routing cases](USABILITY.md#first-acceptance-cases). |
| 7 | Composable workflow execution | done | `team flow` and Stage validate the same graph. Real coding, repair and answer workflows ran in `tests/test_live.py`. The screen has separate evidence below. |
| | **Modes** | | |
| 8 | Direct, Engineering, Parallel, Swarm, Continuous, Custom, by name | partial | All six modes are selectable. Installed checks covered Direct previews, Engineering and Swarm execution, Continuous configuration and an earlier saved Custom workflow. Live execution of every mode is unverified. |
| | **Workflow engine and composer** | | |
| 9 | An engine that runs a graph of nodes and edges | done | `flow.py`, `workflow.py`; the two tests in row 7 |
| 10 | Add, remove and connect nodes by hand | partial | In the native editor, Insert after worked. Remove disconnected the downstream steps. Connect to repaired the graph. I could drag a model to a seat, but could not move a step or draw an edge. |
| 11 | Model, effort, instructions and role on each node | partial | Installed Stage set planner, builder and reviewer models and effort. `tests/js/composer.test.mjs` covers editing instructions and nested roles. Commands have no model. |
| 12 | Swarms inside stages | done | `test_recursive_workflow_finishes_after_its_window_server_exits` used a three-level lead, sub-lead and two-provider team plus an executable gate. |
| 13 | Branches and loops | done | `test_a_workflow_builds_in_parallel_takes_loops_on_a_failing_check_and_is_reviewed` runs real repairs and review. The composer exposes success, failure and maximum traversals. |
| 14 | Iteration limits and completion criteria | partial | The engine enforces applied limits. In Stage, Validate dismissed pending changes. Apply and reopen Limits to confirm values. The eight-hour test used stand-ins. |
| 15 | Save and reuse | partial | A six-node graph retained its model choices, commands, limits and protected paths. Saving omits the top-level task and project. A reused role can still contain a conflicting task. |
| 16 | Change safely while it runs | partial | A build as before. A workflow takes an edit to a step or a loop's `max` through its inbox, checked like a workflow and answered (`test_a_note_and_an_edit_sent_while_it_works_are_acted_on_and_answered`, stand-ins) |
| 17 | The state of the run on the graph | done | `stage/graph.mjs` folds real starts, visits, returns and completions. The installed Stage showed the completed custom workflow, gate outcomes, reviewer, context delivery and revision. |
| 18 | Describe a workflow in words | missing | Creation proposed one answer step. A natural-language edit replaced the objective and left the return edge intact. See [the audit](USABILITY.md). |
| | **Models** | | |
| 19 | Every model the tools offer, none invented, refreshable | partial | Startup saved 17 Claude and 9 Codex entries locally. Two selected checks answered. Availability of the other entries was not retested. Codex omitted its effective model. |
| 20 | A model for each agent or stage | done | The workflow engine uses per-step models, per-take builders and swarm workers. Live evidence in rows 12 and 36. |
| 21 | Effort | done | Per-step effort passed to the real tools in row 36. The inspector offers the efforts in the local listing. |
| 22 | Policies that spend the expensive model where it matters | partial | Explicit per-step and visit-based escalation policies exist. Automatic task-based cost optimisation is absent. |
| 23 | Automatic escalation after repeated failure | partial | Later-visit model and effort rules in the inspector. `test_a_stronger_model_takes_over_after_repeated_failure` uses stand-ins. Quota refusal pauses the run. |
| 24 | Provider and sign-in status | partial | The model menu shows installed tools, check timestamps and returned provider errors. It does not perform a sign-in or probe on startup. |
| | **Overnight** | | |
| 25 | Limits on time, iterations, concurrency and spend | partial | `tests/test_flow_limits.py` covers retries, nested calls, parallelism, interruption, incomplete charges and frozen rates. The live USD test used a Claude ceiling and refused an unpriced Codex step. Installed preview also flags that step. One in-flight call can exceed a USD limit. |
| 26 | Completion criteria | done | For a build: check commands that must exit 0 (`test_claude_and_codex_work_on_one_repository_and_the_checks_decide`) |
| 27 | Checkpoints | done | `state.json` persists the claim before each dispatch and completed steps afterwards. The real interrupted workflow in row 28 recovered its checkpoint. |
| 28 | Recovery | done | `test_a_workflow_killed_part_way_is_carried_on_from_its_checkpoint` recovered via explicit resume. `tests/test_detached.py` kills real local worker processes with stand-in tasks and checks bounded automatic recovery. |
| 29 | Pause, resume, cancel | partial | Stage Stop and Resume use the run checkpoint. The scratch browser test extends a call limit and resumes the same run. A stopped step can repeat. There is no freeze-in-place control. |
| 30 | Keeps going with the window closed; says what sleep does | done | Real recursive workflow after its serving process exited in row 12. The eight-hour offline build also survived server closure and worker loss. `awake.py` requests idle-sleep prevention. Forced sleep, reboot and supervisor loss remain limitations. |
| 31 | The morning: delivered, verified, still wrong, in a few lines | partial | Installed Summary exposed the delivered branch, checks and independent approval. On a failed research task it displayed a positive first finding in place of the actual reason for rejection. |
| | **The eight demonstrations** | | |
| 32 | 1. Claude and Codex on a throwaway repository | done | Installed Stage, a disposable Git project, Claude planning and review, Codex implementation, two deterministic checks and an untouched original branch. Also `test_claude_and_codex_work_on_one_repository_and_the_checks_decide`. |
| 33 | 2. A workflow made in the composer | done | Inserted and connected a new gate in the installed composer, saved and loaded the result, ran it with two real providers and read the Summary. See HANDOFF.md. |
| 34 | 3. Parallel coding agents in isolation | done | `test_a_workflow_builds_in_parallel_takes_loops_on_a_failing_check_and_is_reviewed`: two Codex takes at once, a checkout and branch each, the project untouched |
| 35 | 4. A failing test triggers an improvement loop | done | `test_a_workflow_builds_in_parallel_takes_loops_on_a_failing_check_and_is_reviewed`: the check fails on purpose the first time, its output goes back to the builder, and the second build passes |
| 36 | 5. A different model and effort for each stage | done | `test_a_workflow_builds_in_parallel_takes_loops_on_a_failing_check_and_is_reviewed`: Claude plans at low effort, Codex builds at low, Claude reviews at medium. For Codex this is the model asked for; it does not say which one served |
| 37 | 6. An autonomous build survives closing the window | partial | The eight-hour offline build survived server closure and a killed worker. See `docs/overnight-2026-12-15.json`. A real recursive swarm also completed after serving-process closure. The native window stayed open during the live engineering demo. |
| 38 | 7. Checkpoint recovery and cancellation | partial | Recovery for real (`test_a_workflow_killed_part_way_is_carried_on_from_its_checkpoint`). Stopping a workflow is tested with stand-ins only (`test_stop_ends_a_working_run_cleanly_and_it_can_be_carried_on`) |
| 39 | 8. A custom workflow combining patterns | done | A six-node graph from the installed editor combined planning, coding, two command gates with bounded returns, independent review, delivery and detached supervision. The live failing-loop test in row 35 provides separate repair evidence. |
| | **The stage** | | |
| 40 | A live picture of the agents, from the event log | done | Installed Stage showed live worker progress and completed gates in the [native exercise](USABILITY.md#six-journeys). |
| 41 | Add, remove and reassign agents | partial | Before Start, yes. While it works: the model of a take can change; a take cannot be added |
| 42 | Nested teams that fold away | partial | The live flat team folded and reopened. In the recursive draft I found layer counts but no expandable tree. Nested execution is covered in row 12. |
| 43 | Loops and branches you can see and set | done | Connected a second test to review on success and to build on failure, saved and reloaded the installed workflow and executed it. Row 35 exercises an actual return. |
| 44 | Long unattended runs on the stage | partial | Installed Stage launched a supervised cross-provider workflow. A separate eight-hour local run passed 16 sandboxed checks with one recovery and fresh-server readback. The endurance test used stand-in CLIs. |
| 45 | A message to one agent or a whole team | partial | The workflow accepted a live note. The next reviewer answered inside a verdict after the builder finished. A lane receipt did not establish that the named agent read it. |
| 46 | Slash commands | partial | The slash menu opened. The team command proposed competing builds. Splitting a plan still required separate settings and a merge. |
| 47 | Progress, cost and test results in plain view | partial | Stage exposed checks, elapsed time, provider cost uncertainty and dispatch counts. It did not clearly separate dispatches from usage records or explain every failure. |
| 48 | Easy to go from one agent to many | partial | Team modes, multiple builders and worker counts are selectable. Moving from a solo task to a shared plan required manual configuration. |
| 49 | Conversation history and code one click away | partial | History search found the completed branch and diff. A follow-up after a build started a fresh draft. See row 4. |
| 50 | Clean with two agents, readable with a hundred | partial | Layout tested with a made-up log of 120 agents (`tests/js`); not run |
| 51 | Every control calls the real engine or is not drawn | partial | This is a design requirement. The menu lists limitations. No exhaustive installed check of every control was performed. |
| | **From the pendulum run** | | |
| 52 | A verifier must pass before an answer is called verified | done | `test_an_answer_is_called_verified_only_after_a_verifier_has_passed_it`: Codex recomputed Claude's number, then plain code compared it; without a verifier the same question ends unverified |
| 53 | Rework when verification fails | partial | A refused or failed verify goes back with the reasons (`test_a_failed_verification_sends_the_answer_back_and_then_it_is_verified`, stand-ins) |
| 54 | Each worker's actual job on its tile | done | Stage displayed the individual assignments in the installed three-worker research trial. See the [native audit](USABILITY.md#six-journeys). |
| 55 | Maths shown as maths in a preview | partial | The preview simplifies some LaTeX through plainMaths. Full mathematical typesetting remains unavailable. |
| 56 | The whole answer on the answer card | partial | The card shortens it. A click opens `answer.md`. The audit did not recheck full-length rendering. |
| | **From the outside review of 14 December** | | |
| 57 | A part that needs another part's result can say so, and gets it | partial | `depends_on` on a plan's parts; a dependent starts from its dependency's accepted commit, which is recorded (`test_a_part_that_depends_on_another_starts_from_its_accepted_result_and_the_rest_overlap`). Stand-ins only: no real planner has written such a plan yet |
| 58 | An unordered read of another part's output is flagged before anything is spent | partial | `handoffs.py`, eight cases in `tests/test_handoffs.py`; flagged ahead of the first builder and the planner asked once (`tests/test_flow.py`). Stand-ins only |
| 59 | Independent parts keep running side by side | partial | The same tests check that the unrelated part overlaps the one being waited for. Stand-ins only |
| 60 | A pass counts only for the version of the work it judged | partial | `stale` gates end a run unverified (`test_a_pass_counts_only_for_the_version_of_the_work_it_was_given`). Stand-ins only |
| 61 | One process works a run; work is not committed twice | partial | Exclusive run claims and replay of an already committed step are tested with stand-ins. Live coverage includes recovery during a building step. See row 28. |
| 62 | A missing tool is found before anything is spent | partial | `flow.missing` checks tools before dispatch. A fake absent tool and an unpriced real Codex request both dispatch zero agent calls. |
| 63 | A review is said to be independent only if its provider built none of the work | partial | Installed Stage recorded independent approval from Claude after Codex built the change. Same-provider and multi-builder negative cases have deterministic tests. |
| | **Context and installation** | | |
| 64 | Interoperable project records | done | Both real CLIs used the shared MCP tools. The three-run comparison in HANDOFF.md used identical starting records for the two delivery policies. |
| 65 | Context disclosure and private records | partial | Installed Stage displayed the shareable record delivered to all three agent steps. Counts exclude additional tool lookups. Privacy, import, redaction and supersession have deterministic tests. |
| 66 | Running revision and persisted model checks | done | The installed server displayed its Git revision and matched the worker source hash. Local discovery wrote the normal runtime cache. Two explicitly selected probes answered and their results were read back from disk. |
| | **Intent and usability** | | |
| 67 | Distinguish a diagnostic from a task | missing | Structural validation accepted an unrelated saved role. The five [acceptance cases](USABILITY.md#first-acceptance-cases) are proposed tests. |
| 68 | Independent research, exchange and verified convergence | missing | The three workers received different calculations. The verifier rejected missing exchange. Specialist delegation exists. |
| 69 | Project selection and automatic checks | partial | Recents and test detection worked. The path field could race submission. A native folder chooser was not found. |
| 70 | Demonstrated reduction in human active time | missing | [One paired comparison](USABILITY.md#time-saved) measured execution and inputs. Equivalent human supervision remains untimed. |
