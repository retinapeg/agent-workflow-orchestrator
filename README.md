# Agent Workflow Orchestrator

The macOS app and its `team` command coordinate Claude Code and Codex on questions and
engineering projects. Builders work on isolated branches. The engine checks the results
against explicit gates before delivery.

> **`main` is the stable application.** Run the [release checks](AGENTS.md) before updating it.
> The [historical audit](docs/AUDIT.md) covers `8ceb07cb`.
>
> [Working rules](AGENTS.md) · [Handoff](HANDOFF.md) · [Capability matrix](docs/MATRIX.md) ·
> [Earlier native usability audit](docs/USABILITY.md)

The Stage window and `team flow` share one workflow engine. Stage resolves conversation,
workflow creation, graph edits, engineering tasks and diagnostics locally with zero provider
calls before changing a draft, separates reusable step `role` guidance from task
`instructions`, and binds launch approval to the exact proposal revision. Confirm the project,
role choices, checks and limits before starting a run.

## Install

Use Python 3.11 or newer. Work from the canonical checkout at
`~/Projects/agent-workflow-orchestrator`. Create the virtual environment only if needed.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
env -u TEAM_LIVE python -m pytest -q
```

The default tests use stand-ins. The opt-in live tests require signed-in tools and consume
allowance. See [AGENTS.md](AGENTS.md) before using them. To install the macOS application
in `~/Applications`, run `team app --install` with the virtual environment active.

## The application

Open **Agent Workflow Orchestrator** from Spotlight or the Dock. For the browser UI run
`.venv/bin/team watch` from the checkout. Match the Stage header to
`git rev-parse --short=8 HEAD` after restarting.

**Parallel development.** In a linked Git worktree, `team watch` and `team app` choose
a free loopback port. Each checkout gets its own queue, recovery state and history
under `~/.team/worktrees/<id>/runs`. Reopening the same worktree reuses its data.
Builders within one run still share the assigned project record and can message one
another. Separate previews are independent. Use `--root` and `--port` to override
the defaults or `--out` for commands that produce runs. The primary checkout keeps
its existing data and port 8765.

- **Stage opens in conversation.** Choose a project in the left sidebar or enter a local
  folder path. On macOS, **Projects +** or **File → Open Folder…** (⌘O) opens the folder
  picker. You can also drop a folder on the window or Dock icon. Ordinary folders support
  read-only questions. Changes and project workflows need a Git checkout with a commit.
  Use the bottom prompt for a question or a change. Enter submits, Shift+Enter adds a line
  and the expand button gives more room.
  Search history to reopen runs. Unsent drafts stay in this window only. Use the
  three-dot menu and **Discard draft** to remove the current draft.
- **Review before starting.** Sending a request checks it locally. A project question gets
  a read-only proposal. A coding task proposes an isolated build with checks, agent roles
  and limits. Inspect the project, commands and ceiling before **Approve & run**. Supply a
  missing test command or edit a discovered one in the proposal. A dollar limit uses API
  list prices and the last call can exceed it.
- **Ask for an outcome.** “Get the demo working” proposes engineering work. “How do I
  get the demo working?” asks for advice. When a message could be either, or is both, such as
  “What failed? Fix it”, Stage asks one question first: **Change the project** or **Just
  answer**. “Don’t change anything” keeps it to an answer. “Don’t change anything else” only
  limits the work. “Don’t show the footer on phones” is a rule for your app, so Stage asks
  about that too. After an answer, “in plain English please” goes on with it and “go ahead”
  gets the question. If an earlier request for a working project
  received a read-only answer, **Preview engineering plan** reopens your original request
  for approval. The agent’s suggestions stay in the old conversation. Smoke tests end
  with the run. Stage does not host a persistent app server or merge GitHub branches or PRs.
- **Check a project first.** Ask “Run the tests” on a committed Git project. Review the
  commands, then approve. Each runs in a fresh sandbox on that commit, even if an earlier
  suite fails. There are no model calls or file edits in your checkout. **Preview a fix**
  opens a separate engineering proposal for ordinary failures. It needs a new approval.
  Resolve environment problems before trying a repair. If Stage cannot infer commands
  for every detected suite, use **Add command** and enter one command or several
  `name=command` lines. Use short lowercase names like `unit` and `web`.
  Changed test files or local settings that could hide a suite can block detection.
  A new commit can add checks to an automatic preview. Inspect the new revision and
  the full list before approving again. Stage preserves explicit commands and custom
  wrappers. Check these and monorepos yourself. Discovery cannot infer every layout.
- **Ask for an engineering team.** For example, “Use a swarm of agents to get this
  repository working and tested.” When available, Fable 5.2 or Astra 6.3 plans the
  work and can choose up to two builders by default. Name a count for a specific
  team size. Each builder gets its own checkout and file list. Peers can exchange
  short notes when shared context is enabled. Dependencies start from recorded commits.
  Stage merges locally, runs every check and requires independent review.
- **Open Agent logs** in a running or saved conversation. Choose a planner, builder or
  reviewer to see recorded actions, messages, changes and the result of its turn.
  A sent note gets a retrieval receipt when the other builder reads its mailbox.
  That tells you the tool returned the note. It cannot tell you whether the builder
  understood it. The panel shows recent activity from the local run journal.
- **Research mode** in the sidebar opens a session without a project or task. You can
  also type `/research` in a fresh draft. Choose two to four participants, rounds,
  minutes and a dollar stop. Review the number of live turns before **Start session**.
  Each participant can post to **Group chat**, write in its own **notepad** or pass.
  You see all published entries. Each agent receives only its own previous notes and
  earlier group messages. Open the session in history to read it again.
  **Pause** takes effect between turns. **Resume** keeps the settings and remaining
  allowance. **Stop** ends the session. The macOS sandbox runs Claude Code with a
  subscription, no project tools and no API fallback. Each turn uses allowance,
  including a quiet turn. The last turn may cross the API-equivalent dollar stop.
  This is separate from the task-based independent research workflow.
- **Tests that already fail.** The proposal says whether they belong to the request.
  “Make all the tests pass” or “Get this project working and tested” covers them, for
  one builder or a team. “Add a login page” doesn't. A request to fix one thing covers
  old failures once some of them pass. A failure counts as fixed only when that same
  test runs again and passes. Deleting, renaming or skipping it stops the run. If the
  tests import a module of your project that nobody has written yet, asking for the whole
  project or naming that file makes it part of the work. A missing dependency still stops
  the run before building, unless the request covers failures in another suite.
- **Code you keep for yourself.** Your project notes can say that you write certain
  functions. If the request needs them, a build or a team stops before any builder starts.
  That depends on the planner finding the line, which only stand-ins have done so far.
  The result names the file, the functions and the line in your notes. Write them yourself
  and send the task again, or choose **Allow for one run** and approve the new plan. “Go
  ahead” is not permission, and **Use this request again** asks again. Every build that you
  type starts with this read-only plan. “No plan”, a limit of two calls or a Direct build
  without a planner leaves it out, and the proposal says so. In a terminal, permission is
  a line in the task: `Owner work allowed in this run: ["src/example.py::name"]`.
- **Automatic recovery.** Look for **Recovery plan** before approving. If a check fails
  or review finds a defect, Fable 5.2 or Astra 6.3 can inspect the exact candidate and
  direct an in-scope repair. All checks and independent review must then pass on the new
  commit. By day, a request for a whole working project allows up to three repairs. After the
  first, each starts only if the last one made more tests pass and broke nothing. If a command does
  not name its tests, new output counts as progress. Otherwise the run stops and lists what
  still fails. These plans allow ten starts for one builder and eleven
  for a team of two. Other requests get one repair, with six starts for one builder
  and seven for a team of two. A clean first pass uses three or four. A repair stays in
  the files already changed, or in any unprotected project file while failures that
  belong to the request remain. By day, provider retries default
  to zero on guided plans. A dollar cap serializes calls. Explicit limits,
  unavailable models or “No repairs” can leave guided recovery out.
  Missing permissions, missing dependencies and unrelated baseline failures stop work. Tests
  that the check sandbox or this Mac refuses are left out, and the others are still repaired.
  Only you can accept a passing candidate.
- **Change the team.** “Use Astra 6.3 for recovery” or “Use more agents” can open
  a fresh proposal. A guided single build can become a team with “Spin up a swarm”.
  Manually entered limits carry forward. Suggested limits may change with the team
  size. On an eligible failed team, **Preview recovery** starts from the
  original commit if you approve. Review the new limits. A separate plan leaves the
  previous run intact, including any work still running. **Recheck** tests the saved
  candidate and retains the old allowance. Questions use recorded evidence.
  To recover an earlier read-only answer, use **Preview engineering plan** or reply
  “Go ahead.” Both show the proposal before any agent starts.
- **Choose a custom split.** Ask Stage to split the work across two builders. When another
  provider can review, Stage keeps that provider out of the edits. If you explicitly
  assign both providers to write the merged change, neither can independently approve
  it. The preview warns when you will only be able to inspect the result. Overnight both have
  to approve it, so it can be accepted.
- **Refine the plan.** Send a follow-up to add requirements. Only a clear question or your
  own choice of **Just answer** closes an open plan. “Maybe a captcha?” does not. Use
  **Edit request** to replace the request and **Cancel edit** to leave it as it was. Check
  the full text under **Request to approve**. Ask “What are the limits?” for a local answer.
  If the project moves to a new commit or switches branch, review the refreshed plan before
  approving again. Apply or discard pending command edits first.
- **Check the branch.** Before you approve, the plan says when the checked-out branch is
  not `main`. A build cannot start while no branch is checked out, because its result would
  have nowhere to go. The plan also says how many commits the saved `origin/main` has that this checkout
  lacks. Stage reads only local Git data and never fetches, so there may be more.
- **Follow the work.** The timeline shows agent activity, test failures, repairs and
  reviews. Steering notes reach the next eligible agent step. If the run ends before a
  builder could act on one, the note says so. If the change should have followed a note and
  did not, the reviewer is told to refuse it. The usual ways to ask for other models,
  another team size, other limits or Git, such as “upgrade to smarter models”, are not
  passed on. Stage opens a new plan for you to approve, or says in one sentence why nothing
  changed. A wording that it misses goes to the agents as a note, which can change none of
  these. If you meant the code, as in “push it onto the stack”, you can still send it as a
  note. A project can have models and agents of its own, so “the User model needs an email
  field” is simply sent. **Pause** finishes active workflow steps and saves a checkpoint.
  **Stop** cancels active work. **Resume** is available on eligible workflow checkpoints. A
  paused queued run also holds the queue. If shutdown cannot be confirmed, inspect the
  retained checkout before resuming. Overnight supervision will not automatically replace
  that writer.
- **When a run stops short.** The result says what stopped it, where, and what you can do
  next, in that order. It also says what **Resume** would change. If a limit stopped the run,
  the button reads **Raise the limit** and asks for a high enough number. A step that the time
  limit, the dollar limit or a provider's allowance cut off starts again after that, without the
  files it had not finished. Only an overnight run keeps the files of a builder that an allowance
  cut off. A commit that was made while its builder worked is left out too,
  and kept on a branch of its own. If nothing has changed, the button reads **Recheck**, because
  resuming would only run the same check on the same commit again. Resume is not offered when it cannot help. That is so when a
  part that the run needs has failed for good, or when a run with a dollar limit lost the cost
  of a call. **Open a new plan** then plans the same request from the current commit. A
  permission you gave for one run is not carried over.
- **Review the result.** Open **View changes** and **Summary**. **Accept changes**
  applies the verified commit to the clean original local branch. Ask about a completed
  check to open its exact failure output without calling a model. A failed review
  shows the blocking finding even if the tests passed. A question with a saved
  session can continue after another approval.
- **Recover an unchanged failure.** On eligible runs, **Preview local task** keeps the
  original commands, roles, protections and limits. It separates a clear local goal from
  merge instructions. Check the scope and limits before approving another run. This leaves
  the original checkpoint intact. **Resume** continues the original run within its limits.
- **Advanced** shows the same draft or run on the node graph. Switch back with
  **Conversation**. The native window (`macapp.swift`) and browser use the same local
  server. The record of executed work lives in run directories.
- Engineering, Parallel, Swarm, Continuous and Custom open editable workflows. Select a step to
  edit its reusable `role`, task `instructions` and connections, or drag steps and draw edges on
  the canvas (`Cmd+Z` / **Undo** restores edits, including removed steps and all disconnected
  edges). **Save** keeps the graph, `role` guidance, commands and limits while omitting the
  top-level task and checkout. When opening a template with ambiguous saved `instructions`,
  choose **Retain**, **Edit** or **Remove** before launch.
- **Limits** controls minutes, calls, concurrency, retries, loops, USD and context for a
  workflow. Pending edits in Limits are committed atomically on **Apply**, outside click or
  **Validate** (or blocked visibly without losing edits). In a build, enter one tracked file
  pattern per line to protect the original checks. **Summary** shows gate results, first unmet
  rejection findings, reviewer independence, copyable diff and acceptance commands and shared
  records by step.
- **Work overnight.** Say when: “Get this project working and tested overnight”, “Keep going
  all night until every test passes” or “Finish this tonight”. Stage proposes a supervised run
  of eight hours, with one agent call for every two minutes so that calls do not end it early.
  The first line of the plan shows both before you approve. Another limit wins if you name it,
  such as “for 5 hours”, “until 7am”, “at most 60 calls” or “at most 5 repairs”. “Do it
  overnight”, “not overnight”, “stop at 5am” and “10 hours” change an open plan. “Add an
  overnight shipping option” is ordinary work. Stage reads only the words, so check that first
  line.
- **Repairs at night** have no fixed number. They go on while they make progress. One that
  makes none is undone, and the other tool, Claude or Codex, gets one try. If that fails too,
  the run sets that failure aside and goes on with the rest. It returns to it if the code has
  changed since. If a repair settles what the reviewer objected to and the reviewer finds
  something else, that counts as progress, up to five times. A review without a verdict, or a
  plan that neither tool can give, is asked for again every 20 minutes, up to four times. The run
  ends when every check passes, when nothing is left that agents can repair, or at its limits. A
  failing check never passes. The last message says what works now, what is left and which branch
  holds the work. If newer commits there have not passed every step, it says so. Then take the
  commit that it names, not the branch. If both tools wrote part of the change, both have to
  approve it. With one tool installed there is no second try. Work split between builders is
  repaired on the merged branch, including a part that neither tool could build. The reviewer is
  told which part that was, and without a review the last message names it. The same goes for a
  build whose step time ran out. The checks judge what it finished. A planner guides each
  repair if Fable 5.2 or Astra 6.3 is available and the reviewer's provider built nothing.
  Otherwise a builder repairs it directly.
- **Limit the repairs of a night** by naming a number, or set **Total loop cycles** under Limits
  to fewer than the calls. When they are used up, the run ends as it does by day. A number that
  you named or set also holds when you add **Overnight supervision** later.
- **Usage limits at night** make the run wait instead of ending. It saves its place, shows the
  next try and then goes on with the same step, including files that a builder had not finished.
  It waits until the time that Claude Code or Codex gives. If there is none, or if the tool still
  refuses after it, the run makes one small call every 20 minutes. An outage is handled in the
  same way. Waiting counts toward the hours. The page shows a wait only while nothing else in the
  run works. If a limit resets only after those hours, the part that needs the tool stops and the
  rest goes on. Then the run ends and says when to resume. Stage never switches to an API key,
  another account or the other tool because of a limit, and it never buys credits. The other tool
  plans or builds only if the same call is refused five times although small calls pass.
- **Power at night.** Leave the charger in and the lid open. On battery the plan says so and
  the run waits for the charger before its first step. **Start on battery**, or `--on-battery`
  in the terminal, starts it at once. If the charger comes out and the battery reaches 20
  percent, the run finishes its current step, saves its place and goes on when there is power.
  Waiting for the charger does not count toward the hours.
- **Continuous** starts a supervised build with up to 480 minutes and 240 calls. Other
  workflows can opt in under Limits. It ends like any overnight run. The worker runs
  independently of the window. Its supervisor requests macOS idle-sleep prevention and
  replaces a lost worker at most twice within the same hours.
- **Restarts at night.** If a restart, crash or power cut interrupts an overnight run, the run
  goes on from its last checkpoint when Stage opens, and says so. The app, `team app` and
  `team watch` all do this. A call or a check that the shutdown ended has not failed, and the run
  makes it again. That happens at most three times per run, counting the workers that its
  supervisor replaced. Time while the Mac was off or asleep does not count. A run that you
  stopped or paused, that ended or that has no time left stays as it is. A part that neither tool
  could build does not keep the other parts from going on. Stage does not start the
  Mac, log in or open the app. To open it when you log in, add it under Login Items in System
  Settings. Other runs need **Resume**.
- The revision in the header identifies the server at startup. `/api/version` also gives
  its full Git revision, source status and Python source hash. The model menu shows what
  the installed tools list. Only **Check selected** makes probe calls. Each consumes
  allowance. A requested model is confirmed only if the provider reports its identity.
- **Queue** (**Add to queue**, hold/start, reorder, cancel waiting, clear finished) and
  **Usage** (`Today`, `7d`, `30d`, `All`, daily charts and per-model totals with unknown costs
  shown explicitly rather than as `$0`) open directly as Stage sheets (`#queue`, `#usage`).
- **Evals** (`#evals`) compares isolated coding trials. Start an offline batch, schedule
  finite idle rounds, inspect trial evidence or stop a batch. Live history is separate.
  See [evaluation protocol and limits](docs/EVALS.md).
  `/classic` remains as a tested compatibility route serving Stage under the same script policy.
- The application runs the checkout it was installed from, with that shell's `PATH`. Run
  `team app --install` again after moving the checkout, changing the native window or
  changing your shell setup. Save any unsent text before quitting. After an update, quit
  the old app fully and reopen it from the Dock so its server runs the new revision.

## The commands

| Command | What it does |
|---|---|
| `team ask` | One question to one or several agents, side by side. `--continue RUN` carries a conversation on. |
| `team swarm` | A lead coordinates a team on a question (`--protocol divide` splits subtasks; `--protocol independent` freezes independent reports before one peer challenge round and reconciles evidence and dissent). `--code` enables sandboxed Python; `--check` gates the answer. |
| `team build` | Keeps an agent working in a repository, on its own branch, until your checks pass. `--plan`, `--review` and `--builders N` add a planner, reviewers and parallel attempts. |
| `team accept RUN_DIR --revision FULL_COMMIT --approve-path=FILE …` | Verifies a completed build or workflow and fast-forwards the original clean local branch to the tested commit. |
| `team queue` | Several builds one after another, from a TOML file. |
| `team flow` | A workflow of your own: steps, loops and gates, from a JSON file. See below. |
| `team context` | Inspect, search, add, export, import or measure shared project records. |
| `team app` | The application. `--install` builds it. |
| `team watch` | The same page as a browser tab. |
| `team worker` | Works through the page's queue. The page starts this itself. |
| `team eval` | Run offline comparisons, inspect results, stop work, check authentication with `preflight` or preview a bounded subscription or API-credit trial. |

Each agent is written `provider:model`:

| Provider | Runs on | Needs |
|---|---|---|
| `claude` | Claude Code CLI | your Claude sign-in |
| `codex` | Codex CLI | your ChatGPT sign-in |
| `anthropic` | Anthropic API, billed per token | `ANTHROPIC_API_KEY` and `pip install -e '.[api]'` |
| `openai` | OpenAI API, billed per token | `OPENAI_API_KEY` and `pip install -e '.[api]'` |
| `scripted` | nothing; replays fixed text | nothing (for tests) |

Builds start from committed files on separate local branches. Inspect the diff before
choosing **Accept changes** or using the printed `team accept` command. Confirm the complete
file list in Stage or repeat `--approve-path=FILE` for each changed path. Acceptance requires
passing tests, every configured gate and a separate provider's explicit review of correctness
and scope on that exact commit. If both tools wrote part of the change overnight, both have to
approve it. A tests-only run or a second look by the builder can finish
but cannot be accepted. Moving either branch, switching checkout, leaving local changes or
losing verification evidence blocks acceptance. Older runs remain viewable. Nothing is pushed.

To limit a task to specific files from the first write, include one line such as
`Approved paths: ["src/imports.py", "tests/test_imports.py"]` in the original request.
Use exact repository-relative names. Without a list, a repair can only touch files already
changed in the candidate, or tracked project files while failures from the start that belong
to the request remain. A new path stops the run and preserves the isolated commit.
Review the proposed expansion separately before authorizing a new request. Plans, notes
and test output cannot grant permission. A file boundary cannot decide whether a change
inside a file belongs to the task. Check the behaviour as well as the paths.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/engineering.py` to exercise
the Stage APIs offline. The [reproduction guide](HANDOFF.md) covers the forced worker
interruption and how to retain the disposable project. On your own project, commit
the original tests before launch. Add custom harnesses and fixtures to `protect`.
Leave the standard summary enabled for direct pytest, unittest and Node test commands.
At least one test must pass. Stage also reads Node's standard summaries through
direct `node --test` package scripts. If a green result runs fewer tests than the
baseline and skips or deselects more, verification stops. This includes tests that
previously failed. Counts alone cannot establish that each case ran or that a custom
wrapper did the right work. Keep the independent review and inspect the diff.
Builders must leave assistant instructions and configuration unchanged.

## Workflows

For example, try “Fix app.py. Use Claude for implementation and Codex for independent
review. Allow one repair and zero retries. Limit to 15 minutes and 4 calls.” Confirm
the chosen models, checks and limits in the proposal. A repair sends rejected work back
to the builder. A retry repeats a failed provider call or an unusable verdict or plan.
Both consume call slots. A dollar ceiling requires known prices and stops new dispatches
once reached. An in-flight call can exceed it.

`team flow FILE.json` runs a graph of steps as one run. The steps are `plan`, `agent`, `swarm`,
`build`, `check`, `review`, `verify`, `merge`, `deliver` and `summary`; each has its own model,
effort and instructions. `check`, `review` and `verify` are gates: an edge out of one says
whether it is taken on a pass or on a failure, which is how a failed test loops back to the
builder, at most `max` times. Only an overnight workflow may leave `max` out of a failure edge.
`flow.py` starts with a whole example.

```bash
team flow verified-answer --task "..."      # comes with the tool: one model answers, another must verify
team flow my.json --repo ~/code/shop        # a workflow of your own, on a repository
team flow my.json --check-only              # check it and describe it; run nothing
team flow my.json --set tests.command='pytest -q' --limit minutes=90
team flow --resume RUN --check-only         # validate and describe, no execution
team flow --resume RUN --verify-only        # macOS diagnostic, no agent calls
team flow --resume RUN                      # continue, including any remaining model steps
```

A run ends in one of five ways, kept apart: **passed** (every gate passed), **unverified**
(it finished, and nothing had to pass), **failed**, **stopped**, **out of budget**. A model
never decides which, and a verdict that cannot be read is not a pass. The run writes a
checkpoint after every step, so one that stopped is carried on from where it was, in the same
event log. `team flow` runs in the foreground. Launch through Stage for detached supervision.

### When an engineering check fails

On macOS, direct pytest and unittest checks use fresh temporary storage outside private
run history. The sandbox still denies network access. For direct pytest, a test-only Python
adapter can request real synchronous TCP sockets from the orchestrator. A server must
bind a new port on `127.0.0.1` or `::1` (port zero). The adapter connects only to a live
listener it issued to that check. Other local clients on the Mac can reach a listener
while it is open. Use synthetic data. Fixed ports, wildcard binds, external services,
UDP and child processes receive no such grant. Python `-I` and `-E` retain their
normal environment isolation without the adapter.

Before planning or building, sandboxed macOS builds run approved repository checks
on clean copies of the original commit. Use repeatable commands. This adds a test run
and counts against the workflow time limit. The baseline is recorded separately and
never satisfies a candidate gate. Without the macOS sandbox, the harness reports that
the isolated baseline is unavailable and does not duplicate unsandboxed commands.
Direct Python checks use sources in the verified checkout, including flat and
`src` layouts. The sandbox blocks fallback to the original project sources through
editable installs. The original `.venv` can still supply installed dependencies.
Keep pytest configuration and fixtures inside the project. Direct sandboxed pytest
ignores parent configuration and hooks that could silently filter the suite.

Known setup, permission and resource problems stop work for diagnosis. For direct pytest
and unittest, complete summaries distinguish failures on both revisions from new failures
and changed diagnostics. Direct sandboxed pytest also reports which tests passed and which
test files loaded. Other runners rely on the totals to account for every failure that is gone.
If only failures from the start remain and the request covers them, each repair that makes
progress can lead to the next. A subtest that passes or a test file that loads again is
progress. A test that only now gets to run was hidden before, so it doesn't count as broken.
If the request is about something else, automatic repair stops and says that they failed
before the run. With mixed results the builder sees separate lists.
A new failure merits investigation within scope. One comparison cannot rule out flakiness.
Every failing gate still blocks acceptance.

Checks run in a sandbox. Tests can write only to the checkout and temporary folders, and
only pytest can open local ports. A few system programs, such as `ps`, cannot start. When the
error that ended a test names such a refusal, no agent is asked to repair that test. Repairs go
on for the tests that fail for other reasons. A blocked test never counts as passed, so the run
then stops, names the folder, the program or the network and the tests that needed it, and
suggests what to change. Stage judges each pytest, unittest and
Node test by that error. A `PermissionError` that a test raises itself, one that only appears
in a log and one that a test compares are ordinary failures. Some libraries hide the cause.
SQLite only says “unable to open database file”, so Stage treats that as an ordinary failure.

New multi-suite engineering plans collect
the required results on the same candidate before deciding on repair. A suite that the check
sandbox or this Mac refuses, for example because it writes to the home folder, does not hold
back the repair of another. It never passes. By day a missing dependency, a timeout or an old
failure outside the request still prevents an automatic repair, even when another suite reveals
a regression. Inspect both. An empty change or a failed writer cannot advance to paid
review or acceptance.

Use `team flow --resume RUN --verify-only` on macOS for one candidate stopped at
a sandboxed pytest or unittest gate. For a grouped plan, every command must be a
supported direct runner. Stage validates the saved commands, journal, limits and
Git refs before testing both commits in a disposable local clone. A missing baseline
cannot produce a passing comparison. Only replay commands you trust. The run,
spending ledger and approvals stay unchanged. Ordinary **Resume** reruns the required
checks and may dispatch agents within the remaining limits. In a terminal it first prints
what would be different. A run that reached a limit needs a higher one, such as
`team flow --resume RUN --limit calls=12`.

A swarm step with `"layers": [1, 2, 4]` has one lead, two sub-leads and four leaves under
`"protocol": "divide"` (the default). With `"protocol": "independent"`, researchers answer the
same question in isolated directories, all first reports freeze (`reports_frozen`) before one
bounded `:challenge` round, and the lead reconciles `## Evidence`, `## Agreement` and
`## Dissent` before deterministic protocol verification. Every dispatch, including nested calls
and retries, shares the parent run limits. A swarm still needs a gate to produce a verified
answer.

**Shared context.** A repository workflow defaults to `"context": "selective"`. Choose
`all` for all shareable project records or `none` to disable the store for this run.
Private records are excluded from sharing and export. Claude and Codex can search,
read and add records through MCP when the step has tool access. `team context measure RUN`
reports characters prepared per step and provider token counts separately.

**Cost.** Claude Code reports its own cost. For everything else the tool estimates what the run
would have cost on the API, from token counts and the list prices in
`src/agent_arena/prices.toml`, and marks it `≈$0.0123 at API prices`. A model with no price is
shown as cost unknown, never as zero. To change prices, copy that file to
`~/.agent-arena/pricing.toml` or pass `--pricing`.

With `limits.usd`, the engine checks model prices before dispatch, reserves a call on
disk and runs one agent at a time. It stops when a charge is missing, estimated from
incomplete data, or uncertain after interruption. Codex can return token counts without
confirming which model ran. In that case the requested model gives an estimate only.
A capped workflow stops before another dispatch, even if you raise the dollar limit.
Claude receives the remaining USD limit. A final in-flight call can
overshoot. This controls API-equivalent spend between calls. It cannot cap subscription
usage or guarantee a provider-side billing ceiling.

## Where things are kept

In the primary checkout, runs live in `~/.team/runs/`, one folder each. A run's
`events.jsonl` is the only record of what
happened: every model call goes through `run_agent` in `agents.py`, and everything an agent does
is appended there, one JSON object on each line, numbered by `seq`. Anything that shows a run
(the stage, a terminal, a test) reads that file. `inbox.jsonl` in the same folder is what you
told the run while it worked; an empty file called `STOP` stops it.

Workflow checkpoints are in `state.json` and a short report is in `summary.md`. The run
root also holds `_models.json` for local discovery and explicit checks, `_workflows/`
for saved graphs and `_context/` for project records. Evaluation summaries and per-trial
measurements live separately under `_evals/offline/` and `_evals/live/`.

## What is in the box

| Module | Job |
|---|---|
| `agents.py`, `streams.py`, `pricing.py` | The one place a model is called, the parsing of each tool's output, and what it cost. |
| `events.py`, `runs.py`, `history.py` | The event log, run folders with their stop signal and inbox, and a summary of every run. |
| `ask.py`, `swarm.py`, `build.py` | The three ways of working: side by side, a lead and a team, and build until the checks pass. |
| `workflow.py`, `flow.py`, `verdicts.py`, `workflows/` | Workflow validation and budget rules; the graph execution engine (`team flow`); candidate-bound verdict parsing, rejection summaries and mail replies; built-in workflow templates. |
| `handoffs.py` | What the parts of shared-out work need from each other: which must wait for which, and where a plan leaves that unsaid. |
| `coderun.py`, `process.py` | Run agent-written Python in the macOS sandbox, and run any process so it can be stopped cleanly. |
| `registry.py`, `catalog.py` | Local discovery and the results of explicitly selected probes. |
| `detached.py`, `awake.py`, `power.py` | Bounded worker recovery, going on after a restart, idle-sleep prevention and the charger. |
| `context.py`, `context_mcp.py` | Shared project records, export, import, measurement and MCP tools. |
| `version.py` | Loaded backend revision and source hash. |
| `intent.py`, `recipe.py`, `launch.py`, `jobs.py` | Local zero-probe intent routing, role-conflict checks and proposal revision binding; build/answer proposals; starting or resuming runs; the persistent queue. |
| `watch.py`, `stage/` | The local `127.0.0.1` server and the Stage ES-module interface (including `stage/panels.mjs` for Queue, Usage and git diff commands). |
| `sessions.py`, `projects.py` | The names, pins and groups you gave runs, and the repositories builds work in. |
| `app.py`, `macapp.swift` | The installer and the native window. |
| `replies.py` | Find the JSON in a model's reply. |

Before a change is called done:

```bash
.venv/bin/ruff check src tests design && .venv/bin/ruff format --check src tests design
MYPYPATH=src .venv/bin/mypy --config-file pyproject.toml src/agent_arena
node --test tests/js && node --test tests/js/*.test.mjs
env -u TEAM_LIVE .venv/bin/python -m pytest -q
env -u TEAM_LIVE .venv/bin/python tools/stagecheck/workflows.py
env -u TEAM_LIVE .venv/bin/python tools/stagecheck/engineering.py
```

After a change to routing, recovery or final messages, also run
`env -u TEAM_LIVE .venv/bin/python tools/stagecheck/outcomes.py`. It types a sentence for each
of several small projects in headless Chrome and follows it to the end with stand-ins.
After a change to overnight runs, run
`env -u TEAM_LIVE .venv/bin/python tools/stagecheck/overnight.py` as well. One typed sentence
has to become a tested result there without anyone touching the run, through five repairs, two
usage limits, a lost worker and a simulated power cut.

## Earlier work

- The [previous main](https://github.com/retinapeg/agent-workflow-orchestrator/tree/765904e2c350028aa54aa514b8de737ea4e00f21)
  retains the contest, queue samples, `[bench]` dependencies and retired commands
  `hack`, `dev`, `doctor`, `status`, `results`, `open`, `verify`, `integrate` and `bench`.
  The current `team accept` updates the original clean checkout. Check the revision
  when migrating because both packages report version 0.4.0.
- [Autobuild](https://github.com/retinapeg/agent-workflow-orchestrator/tree/0f0b05e5c9f27669b58ebcc35c774e50f83a074c)
  is historical. Desktop swarm `9a10da8` informed dispatch accounting and source
  identification. Recovery `d904230e` informed supervision and verification.
  See [HANDOFF.md](HANDOFF.md) for the integration decision.

## License

MIT
