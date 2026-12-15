# Workbench

- **id** `bench` · **name** Workbench · **your port** 9343
- **At the centre:** the code.
- **The idea:** the change itself fills the window. Agents work on it in front of you, and you talk to
  them on the lines they touched.
- **From Apple's world:** Xcode's editor, Pages (comments in the margin, tied to the words they are
  about, with collaborators' coloured carets), Final Cut Pro auditions (one place holds alternate
  versions; you flip between them, compare, then commit one).

You may improve any detail below. You may not change what sits at the centre: the middle of the window is
always code, or for one step the plan as a document. No chat column as the main area, no canvas of
tiles. Those are the other two directions, and the three must look different at a glance.

The danger in this direction is looking like every code editor: a file tree, tabs, a terminal, a status
bar. Leave all of that out. This is not an editor with an assistant bolted on. It shows one change, large
and calm, with the people working on it present in it.

## The window

- **Sidebar**, floating and translucent, about 230 wide: the table of contents of this piece of work,
  never of the whole project. In `solo`: the files in the change with their counts. In `team`: first the
  steps of the work as a short list, each with the avatars of who does it (Plan, Takes, Tests, Review),
  then the files of the take being looked at. In `night` and `morning`: the 14 packages grouped by team,
  each with a mark for its state. Nothing administrative.
- **The code**, the wide middle. One file at a time, comfortable line height, line numbers, added and
  removed lines distinguished by a sign in the gutter and by tone. No syntax rainbow: at most two quiet
  tones (comments and strings), so the change is what the eye sees.
- **Agents are present in the code.** An agent writing in the file being looked at has a caret in its own
  colour with a small name flag, and its lines appear as it writes them. In the toolbar, the avatars of
  everyone on this work; the ones working are alive.
- **The margin**, trailing, about 310 wide: notes tied to lines. Your questions, an agent's explanation of
  what it changed and why, a reviewer's remark. A thin connector joins a note to its line when either is
  hovered or selected. At the foot of the margin, the one place to type: with lines selected it reads
  "About these lines", otherwise "Ask or tell". It names who will receive it, and that can be changed.
- **The take bar**, a slim strip above the code, only when there are several takes: A, B, C as one
  segmented control, each with a mark (round, tests so far, chosen, stopped), and "Compare" to put two
  takes of the same file side by side.
- **Toolbar**, no background bar: leading: sidebar toggle and the work's title; centre: the avatars;
  trailing: margin toggle and one tinted main action that fits the moment (Keep, Keep Take B, Keep all 12).

## The five moments

**new.** The window opens on your own code, with what the app noticed pinned to it. The file is
`almanac/sync/uploader.py` near line 88 (its old `upload` function is the removed side of the `uploader`
diff in the story, including the TODO line). In the margin beside that line: "A note you left here" with
"Start on this". At the top of the margin, a short "Today" note from Sonnet: main is clean, 128 tests
pass, and "The last import was slow: 41 seconds yesterday" with "Look into it". Sonnet's avatar is in
the toolbar. Selecting any lines turns the foot of the margin into "About these lines". "Look into it"
leads into `solo`.

**solo.** The middle shows `almanac/store/writer.py` with the change in place. In the margin, top to
bottom: your question; the finding (the small bar of where the 41.2 seconds went); Sonnet's explanation
tied to `write_rows`; what was checked (129 tests pass, 41.2 s to 3.4 s). The sidebar lists the two
files; the test file opens in the middle when chosen. Each changed block has a quiet "Undo this block"
on hover. When Leo sends the `--safe` follow-up (offered as a suggestion at the foot of the margin;
typing works too), Sonnet's caret appears in `almanac/cli/import_cmd.py` and writes the new lines while
he watches; the sidebar gains the file; the margin gains the reply. Then the request that outgrows one
agent is the suggestion, and Sonnet's offer appears in the margin with "Bring in a team" and "Just you
and me".

**solo → team, the important transition.** "Bring in a team" keeps the code where it is and grows the
frame around it: the take bar slides in above the code, the steps appear at the top of the sidebar, more
avatars join the toolbar, and the middle moves to `almanac/sync/uploader.py`, where the work now is.

**team.** Opens at 11:01, mid-work, looking at Take A's `uploader.py` while Astra writes in it.
- **Takes.** The take bar shows A (Astra · round 2 · 44 of 47), B (Sonnet with Haiku · in review), C
  (Sol · round 2 · 41 of 47). Choosing one shows that take's version of the file. "Compare" shows two
  takes side by side, each under a small heading with its tests, its size and its review. This honest
  side-by-side of competing versions is the signature of this direction. Make it excellent.
- **The plan** is the first step in the sidebar. Choosing it shows Opus's five points in the middle as a
  short, well-set document, not as code. A point can be commented on in the margin like a line of code.
- **Reviews are margin notes on lines.** In Take B, Astra's review sits beside line 24 of
  `almanac/sync/progress.py`: "Sent back", with its words. In round 2 the fix (`progressFix`) appears
  and the note becomes "Approved".
- **Give a task to a chosen model:** each step in the sidebar shows who does it. Clicking the avatars
  opens a small popover: the five models with a line each. Change Take B's reviewer from Astra to Opus;
  it says "from the next round". "Add a step" at the foot of the list hands the upgrade note to Haiku.
- **Put one pattern inside another:** Take B's row shows two avatars and "a pair: Sonnet builds, Haiku
  writes the tests". Any take's row has "Add a partner" and, when it has one, "Work alone". "Add a
  take" adds one.
- **Change effort:** the same popover has three stops, Light, Balanced, Deep, with "Applies from its
  next round."
- **Step in on one agent, on the very line:** in Take A, the import of `requests_toolbelt` is visible
  near the top of the file (`astraDependency`). Select those lines (or click the suggestion): the foot of
  the margin reads "Tell Astra about lines 3 to 4". Send the note. It appears in the margin tied to
  those lines with "Delivered · Astra will read this at its next step", then "Read 11:02", then Astra's
  reply under it, and Astra's caret removes the two lines and starts rewriting with `http.client`.
- **Stop:** a take's menu in the take bar has "Stop this take". The toolbar's overflow has "Stop
  everything", confirmed in a small popover in the page.
- **Outcome:** B is marked "Chosen", C "Stopped after 3 rounds", A "Also passed". The main action becomes
  "Keep Take B". The overnight request is then the suggestion, and Opus's offer appears in the margin
  with its limits and "Start at 23:00" / "Start now".

**night.** 01:38. The sidebar lists the 14 packages under their four teams, with each team's lead, and a
mark per package: ready, working (with its round), waiting, needs you. A slim line above the code states
the run: "Tests to pytest · 6 of 14 ready · 212 of 600 calls · until 07:00", with Pause and Stop. The
window opens on the one thing that needs him: `pyproject.toml`, with the six proposed lines shown as a
block that is waiting, and "Allow these 6 lines" / "No, find another way" on the block itself; Sonnet's
reason is the margin note beside it. Choosing a ready package shows its converted tests (write a
plausible unittest-to-pytest change for one or two packages, consistent with the story's counts).
Choosing a working one shows its agent's caret at work. A team's heading in the sidebar has Pause. A
note to Opus is sent from the foot of the margin, with the same receipt.

**morning.** 07:12. Review, one change at a time. A slim review line above the code: "1 of 12 · ingest ·
31 tests pass · coverage 84% to 91%" with Keep, Send back and Next; the sidebar marks each package as it
is dealt with; "Keep all 12" is the main action. Opus's summary (headline, coverage 81.2% to 86.4%, 418
of 600 calls, finished 05:12) is the first margin note. `units` shows the two tests that depend on order
(`unitsOrder`) with Sonnet's explanation in the margin and "Work on it with Sonnet", "Send it back with
a note", "Leave it for now". `cli` still shows its waiting block. "Work on it with Sonnet" opens
`almanac/units/tables.py` (write a short plausible version with the module-level cache) with Sonnet's
caret present and the foot of the margin addressed to Sonnet: the loop closes where it began.

## Guard rails

- No file tree of the project, no tabs, no terminal pane, no status bar of branch names and encodings.
- The margin is not a chat panel. Notes sit beside what they are about; only a few are visible at once.
- Raw command output never appears. "129 tests pass" is the result; the command is a detail on hover.
- At thumbnail size this direction reads as: a page of code with coloured carets and a few notes in the
  margin.
