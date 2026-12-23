# Looking at the stage without the real window

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/team_exchange.py --repeats 4`
on macOS to exercise engineering swarms. The stand-in builders exchange unpredictable
values through real MCP processes. The check compares their replies with the mailbox,
the event journal, Git commits and independent test results. It also exercises two
ordered changes to one file and an attempt to write outside an assignment.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/outcomes.py .venv/outcome-shots`
to type one ordinary sentence for each of several small projects in Chrome and follow it to
the end. One project starts with six failing tests, needs two further repairs and is accepted.
Its original tests then pass in the destination. In another the builder stops making progress,
so the page has to say what stopped the run, where and what to do next, offer nothing to accept
and open a new plan for the same request. A third has too few calls for its last repair. The page
asks for a higher limit, refuses one that is still too low and then finishes the same run. Two sentences are neither
clearly a question nor clearly work, so the page has to ask before it proposes anything. An
open plan takes a polite addition and survives an unclear message. Two
projects keep functions for their owner. Both stop before a builder starts, “go ahead” only
opens the question, and the allowed run is accepted. The last project has six tests that fail for
real and one that only the check sandbox blocks. The six are repaired. Then the run stops and
names the folder that the blocked test needs. The stand-ins can only do what each case says. The
screenshot directory is optional. It takes about a minute and a half.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/overnight.py .venv/night-shots`
on macOS for one overnight run that nobody looks after. One sentence is typed in Chrome, the
plan has to show eight hours and 240 calls, and approving it is the last input that the run
gets. The project starts with six failing tests. The builder finishes one function per turn, so
the run needs five repairs. On the way Claude and Codex each report a usage limit, and the page
has to say when the next try is. The worker is killed during a test and its supervisor replaces
it. Then the supervisor and that worker are killed in the middle of a builder's turn, and the
app closes. When the app is opened again, it has to say that the run went on by itself. The same
run then has to finish. Its commit must pass the project's own tests in a fresh clone, and the
original checkout must be as it was. Opening the app once more must start nothing. The exercise
signals only processes that it has verified as its own. Every model is a local stand-in, and so
are the programs that name the power source and the time of the last start. The Mac itself is not
restarted, and the charger is never out. The screenshot directory is optional. It takes about a
minute.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/research.py .venv/notes-shots`
for the task-free session and per-agent log journeys in Chrome. It compiles a local
stand-in with the macOS Command Line Tools, checks that its sandbox blocks subprocesses,
and verifies notepad separation, group messages, pause, resume, stop, history and
draft retention. The screenshot directory is optional. Neither exercise uses a live account.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/evals.py .venv/eval-shots`
for the offline Evals journey. It uses a fresh Stage home and an isolated Chrome profile,
compares two panels, checks the synthetic scope violation and checkpoint recovery, switches
to empty live history and stops an idle schedule. It verifies the draft, local records and
server restart. The screenshot directory is optional.

These tools exercise the page separately when native window automation is unavailable.
Report which interface was exercised. None of these tools is part of the application.
To run an exercise from a copy, use a Python environment whose `.pth` file names the copy's
`src`. The Evals worker starts without `PYTHONPATH`. Otherwise it loads the checkout and reports
that the harness changed.

Run `env -u TEAM_LIVE .venv/bin/python tools/stagecheck/conversation.py .venv/chat-visuals`
for the everyday journey. A fresh Chrome profile drives the real local page with keyboard
and pointer input. It uses two disposable Git projects and stand-in CLIs. The exercise
checks approval, command discovery, limits, repair, steering, Pause, Resume, diff, local
acceptance, search, continued questions, Stop and discarding just one draft. It follows
the evidence links to the exact failed check and review. A second change passes tests
and fails review. Acceptance must stay unavailable and the destination must still match
the original accepted commit and pass its four tests. The exercise opens the Advanced inspector
and model list, edits a draft in multiple turns and moves the second project to a new
commit, then changes branch without moving the commit. Stale approvals must fail
without dispatch. The exercise enters two checks together, adds suites while an automatic
proposal is open and checks both reapproval and conversion to a build.
It compares a fresh two-builder plan with the proposals recovered from a synthetic
read-only answer via the preview button, a follow-up and the reuse menu. Each must
show the same approval revision and independent reviewer without starting a run.
It also checks unapplied command edits, runs a passing and
a failing suite with zero calls, opens a new fix proposal and recovers just the local
objective from a synthetic unchanged failure without altering its log. Omit the last
argument to skip screenshots.

Run `.venv/bin/python tools/stagecheck/workflows.py .venv/stage-visuals` for a self-contained
exercise in a disposable home with stand-in CLIs and a headless Chrome profile. It checks
the displayed revision, the switch to Advanced, Custom save and reload, spending the last call, Resume, a nested
Swarm and a supervised Continuous build. The builder changes a protected test and the
exercise verifies the original test ran and survived. Omit the last argument to skip pictures.
This exercises the real page and engine with synthetic replies.

The macOS endurance exercise runs once in the foreground. It closes its own disposable
server, checks the child PID, supervisor and run directory, then interrupts that test
worker during a command. A replacement must complete the run with exactly one planner,
builder and reviewer dispatch each. The test compares the resulting commit with the one
written before interruption and reads back the outcome through another scratch server.
Both CLIs are local stand-ins. The supervised workflow holds an idle-sleep assertion.

    .venv/bin/python tools/stagecheck/endurance.py               # short rehearsal
    .venv/bin/python tools/stagecheck/endurance.py --seconds 28800  # eight real hours

Each sandboxed command samples the protected test at most 15 seconds apart. Long tests
checkpoint at least every 30 minutes between commands. The run limit includes three
minutes of startup and recovery headroom. The harness allows another minute for shutdown.

For the manual tools below, start a page server on a scratch run folder first, never on `~/.team/runs`:

    .venv/bin/python -m agent_arena watch --root /some/scratch/root --port 8790 --no-open

- `sshot.mjs` (with `cdp.mjs`): drives a headless Chrome with a throwaway profile and saves
  pictures. `node tools/stagecheck/sshot.mjs --url http://127.0.0.1:8790/ --steps steps.json
  --w 860 --h 851`. A step is one of `{"eval": "js"}`, `{"wait": ms}`, `{"out": "/abs.png"}`,
  `{"click": "css"}`, `{"type": "text"}`, `{"key": "Enter"}`. Leo's window is 860 by 851.
- `wkshot.swift`: the same in WebKit, the engine the application's window uses, off screen.
  `swiftc wkshot.swift -o wkshot`, then `WK_VISIBLE_TIMERS=1 ./wkshot <url> <out.png> <seconds>
  [script]`.
- `windows.swift`: lists the application's windows and their sizes. `swiftc windows.swift -o
  windows`.
- `big_swarm.py`: writes a made-up 111-agent swarm into a run folder and holds it open, to see
  how a crowd is drawn. `.venv/bin/python tools/stagecheck/big_swarm.py /scratch/root 120`.
