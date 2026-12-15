# Stage

- **id** `stage` · **name** Stage · **your port** 9342
- **At the centre:** the agents.
- **The idea:** everyone working on it is on screen at once, and you can walk up to any of them.
- **From Apple's world:** Freeform (a dotted canvas that pans and zooms, a small floating toolbar),
  FaceTime (a tile per participant, the active one alive), Stage Manager (a strip of recent piles down
  the side).

You may improve any detail below. You may not change what sits at the centre: the middle of the window is
a stage with the agents on it as live tiles, and the things they make as objects beside them. No chat
column as the main area, no code editor as the main area. Those are the other two directions, and the
three must look different at a glance.

The danger in this direction is looking like a node editor for engineers: boxes, ports and wires. Avoid
it completely. Tiles are people at work, not nodes. Order is shown by position (left to right) and by
light, soft connecting strokes, never by wiring that the user must manage. Groups are shown by enclosing
(a rounded region around its members), not by lines.

## The window

- **The stage** fills the window: a calm surface with a faint dot grid. It pans (drag empty space) and
  zooms (a small control in a bottom corner: minus, percentage, plus, and "Fit"; double-click a group to
  zoom into it). Use `ctx.local` and `ctx.scale` for pointer maths.
- **Rooms strip**, down the leading edge, about 84 wide, floating and translucent: recent pieces of work
  as small live piles (a cluster of the avatars involved, a short title under it), newest at the top,
  from `story.project.earlier` plus the current one. A plus at the bottom starts a new room. Traffic
  lights sit at its top.
- **Tiles.** An agent's tile: its avatar (large), its name, its part in this work in a few words, an
  effort ring of three segments around the avatar, and two or three lines of what it is doing right now,
  which move while it works. A finished tile is still. A tile can be selected.
- **Objects.** What agents produce stands on the stage as its own thing beside its maker: a plan (a few
  lines of text on a card), a change (file name, counts, a few real lines of the diff), a test result (a
  count and a mark), a finding (the small bar of where the time went). Objects open: a change opens the
  full code in a large sheet over the stage.
- **The say bar**, a floating capsule at the bottom centre. It shows who it is addressed to: with nothing
  selected, "Say something to everyone"; with a tile selected, that agent's avatar sits inside the bar
  and it reads "Say something to Astra".
- **The bench**, a small floating tray near the bottom leading corner: the five models as avatars that
  can be picked up and dropped onto the stage or onto a tile, and under them three arrangements that can
  be dropped onto a tile or group: "Several try it", "A pair", "A team of teams".
- **The inspector**, trailing, about 300 wide, floating, shown when something is selected. For an agent:
  name, what it is doing, model (five choices), effort (three stops), your exchange with it, and Pause
  and Stop. For a change: its files. It closes when nothing is selected.
- **Toolbar**, no background bar: the work's title on the leading side (after the rooms strip); trailing:
  inspector toggle and one tinted main action that fits the moment (Keep, Start at 23:00, Keep all 12).

Everything that can be done by dragging can also be done in the inspector. Dragging is the delight, not
the only way.

## The five moments

**new.** A room with someone already in it. One tile stands on the stage: Sonnet, "I have read
almanac." Beside it, what it noticed (`story.project.pulse`) as four small notes laid on the stage, two
of which can be started ("The last import was slow", "A note you left in the code") with one click. The
bench shows who else could be brought in. The say bar is addressed to Sonnet. Never an empty canvas
with a prompt.

**solo.** The exchange as a short line of things on the stage, left to right: your question (a speech
card from "You") → Sonnet's tile, speaking the answer in brief → what it made: the finding (where the
41.2 seconds went), the change to `writer.py` (14 added, 8 removed, with real lines), the checks (129
tests pass, 41.2 s to 3.4 s). The second exchange (`--safe`) continues the line or starts a second row.
Selecting Sonnet shows the full conversation in the inspector, where Leo can read every word and reply;
the say bar does the same. Opening the change shows the whole diff. The request that outgrows one agent
is offered beside the say bar as a suggestion (tap to send; typing works too), and Sonnet's offer
appears on its tile with "Bring in a team" and "Just you and me".

**solo → team, the important transition.** "Bring in a team" brings agents onto the stage from the
bench: they travel from the tray to their places while the view eases out to fit them. Sonnet stays
where the eye can follow it and becomes part of Take B. The earlier change stays on stage, small, at
the far leading side: this is the same work, grown.

**team.** Opens at 11:01, mid-work. Left to right:
- Opus with its plan card (five points; opens to read).
- Three takes, stacked vertically, each a rounded region with its name: **Take A** holds Astra. **Take
  B** holds Sonnet and Haiku together, with a small caption "a pair: Sonnet builds, Haiku writes the
  tests". **Take C** holds Sol. Each region shows its round and, after its builder, a test result object
  (44 of 47 and so on) that updates.
- The reviewers, each attached to the take it reviews: Opus for A and C, Astra for B. Astra's review of
  Take B is a note object pinned to the take: "Sent back", with the line it is about.
- At the far trailing side an empty place labelled for the chosen take. When the run ends, Take B moves
  into it.
Things move: the "doing now" lines change, test counts update, Take B goes from "in review" to
"approved", Take C keeps trying.
- **Give a task to a chosen model:** drag Opus from the bench onto Take B's reviewer and it becomes the
  reviewer ("from the next round"). Or change it in the inspector. Drag Haiku onto empty stage and tell
  it something ("Write the upgrade note") to add a task.
- **Put one pattern inside another:** Take B already shows it. Drag "A pair" onto Take C, or drag Haiku
  into Take C's region, and it becomes a pair. Drag an agent out of a region to undo it.
- **Change effort:** click an agent's effort ring to step through Light, Balanced, Deep, or use the
  inspector. A small caption says "from its next round".
- **Step in on one agent:** select Astra. The say bar now addresses Astra. Send the note. It travels to
  the tile and sits on it as a small unread note: "Astra will read this at its next step". A moment
  later it is marked "Read 11:02", Astra answers (shown on the tile and in the inspector), and its
  "doing now" changes to the new approach.
- **Stop:** each take has Stop in its inspector (and on the region when hovered). A quiet "Stop
  everything" lives in the toolbar's overflow, with a small in-page confirmation.
- **Outcome:** Take B moves to the chosen place, Take A stands beside it as "also passed", Take C dims as
  "stopped after 3 rounds". The main action becomes "Keep Take B". The overnight request is then offered
  beside the say bar, and Opus's offer appears on its tile with the limits and "Start at 23:00" / "Start
  now".

**night.** 01:38. The view is further out. Opus at the leading side. Four regions, one per team (Data
in, Data out, Command line, Extras), each with its lead's tile and, inside it, small tiles for its
packages in their states: ready, working (alive, with its round), waiting, and one that needs you. A
quiet readout in the toolbar: "212 of 600 calls · until 07:00 · 6 of 14 ready". The `cli` tile is the
one warm thing on the stage: "Needs you". Selecting it shows Sonnet's request, the six lines of
`pyproject.toml`, and "Allow these 6 lines" / "No, find another way". Double-click a team to go into
it: its packages become full tiles with their live lines; a breadcrumb at the top leads back out. Select
a team's region to Pause it. Say something to Opus through the say bar, with the same travelling note
and receipt. A slim time strip along the bottom ("23:00 … 01:38") marks the night's events
(`night.log`); hovering or clicking a mark shows what happened then.

**morning.** 07:12. The stage at rest. The twelve ready packages have gathered into one neat shelf,
"Ready · 12", each a small card with its tests and coverage, with "Keep all 12" as the main action and
Keep on each. Two things stand apart, in the middle: `cli`, still waiting for its answer, and `units`,
which gave up, with Sonnet's explanation and the two tests as code, and its three choices. Opus's
summary card states the headline, coverage and calls. "Work on it with Sonnet" brings a Sonnet tile
beside `units` and addresses the say bar to it: the loop closes where it began.

## Guard rails

- Keep text on the stage short. Long reading belongs in the inspector or an opened object.
- Nothing on the stage is a form field. Choices are made by acting on things: dropping, clicking a ring,
  choosing in a small popover attached to the thing.
- Do not draw arrowheads everywhere. One soft stroke between a maker and what follows is enough.
- At thumbnail size this direction reads as: things placed on an open surface, a capsule at the bottom,
  a thin strip at the side.
