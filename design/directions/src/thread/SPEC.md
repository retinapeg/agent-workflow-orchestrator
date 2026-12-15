# Thread

- **id** `thread` · **name** Thread · **your port** 9341
- **At the centre:** the conversation.
- **The idea:** one conversation that grows from you and one agent into a whole team, and back again.
- **From Apple's world:** Messages (a group conversation, delivery and read receipts, suggested replies)
  and Shortcuts (a sentence whose changeable parts are tokens).

You may improve any detail below. You may not change what sits at the centre: the middle of the window is
always the conversation. No canvas of tiles, no code editor as the main area. Those are the other two
directions, and the three must look different at a glance.

## The window

- **Sidebar**, floating and translucent, about 240 wide. The project's name at the top (it opens a small
  menu: almanac, and "Open another folder"). Under it, conversations: the live one first, with the
  avatars of who is in it and one line of what is happening now; then the earlier ones from
  `story.project.earlier`. Nothing else. No sections for queues, usage, models or settings.
- **Toolbar**, no background bar: sidebar toggle and the conversation's title on the leading side; on the
  trailing side "Changes" (opens a trailing inspector, about 320 wide, holding the change itself: files,
  the code, Keep and Discard) and a new-conversation button.
- **The conversation**, one column about 700 wide, centred in the space left.
  Your words are tinted bubbles on the right. Agents' answers are open text on the left under their
  avatar and name, so explanations and code can breathe. Short status lines from agents are small and
  quiet.
- **The composer**, a floating capsule pinned at the bottom of the column. On its leading edge sits the
  **cast**: the avatars of everyone in this conversation. It is the one place that always says who is
  working. Then the text field, then Send (tinted). While agents are working Send becomes Stop.
- **Suggested replies.** Above the composer, the next line of the story is offered as one or two quiet
  suggestions (as Messages offers replies). Tapping one sends it. This is how Leo plays the story
  without knowing the script; typing his own words must also work.

## The five moments

**new.** The conversation has already begun: Sonnet has read the project and says so, in a first message
of its own. What it noticed (`story.project.pulse`) is in that message as a short list of real facts, two
of which can be started with one tap ("The last import was slow", "A note you left in the code"). The
composer is at the bottom, where it always is, with Sonnet alone in the cast. The sidebar shows the
earlier conversations. The middle of the screen holds content, never a lone prompt.

**solo.** The exchange in `story.scenes.solo.turns`. For each of Sonnet's answers:
what it did, folded into one quiet line that opens ("Read 2 files, ran a profile, edited 2 files, ran the
tests · 1 min 52 s"); the finding as a small proportional bar (where the 41.2 seconds went); the
explanation; the change as a card showing the first lines of the real diff, which opens the Changes
inspector; what was checked, as two plain lines with marks. When the reply is the newest one, it arrives
as if being written. After the second answer a slim strip above the composer says what is waiting: "4
files · 37 added, 10 removed · not kept yet" with Keep and Discard.
Then the request that outgrows one agent (`solo.next.you`) is the suggested reply. Sonnet answers with
its offer and two buttons.

**solo → team, the important transition.** "Bring in a team" must feel like people joining a
conversation. The cast in the composer grows from one avatar to five. The title changes. A card appears
in the conversation: the plan-and-people sentence (below). Nothing is replaced; the earlier messages are
still above.

**team.** Opens at 11:01, mid-work.
- **The sentence.** At the head of the team's part of the conversation, one sentence states the whole
  arrangement, with tokens for everything changeable:
  "**Opus** plans with **Deep** effort. **Astra**, **Sonnet with Haiku** and **Sol** each try it
  separately. **The tests** pick. **The other family** reviews. Up to **3** rounds each."
  A token opens a small popover anchored to it. A model token: the five models with avatars and a
  one-line note each, and the three effort settings. "Sonnet with Haiku": shows the pair inside
  ("Sonnet builds · Haiku writes the tests"), with "Make it one agent" and a way to add a partner to any
  other take. "The other family": who reviews which take, each changeable. "3": a stepper. Add a take,
  remove a take. Under the sentence: "Also: Haiku writes the upgrade note when a take is chosen", which
  Leo can add or remove.
- **Agents speak at milestones only.** Opus posts the plan (five points, foldable). Astra: "Take A: 44 of
  47 tests pass. Three fail." with the three names. Astra's review of Take B, quoting the line it is
  about. These are real messages with avatars.
- **The dock.** Pinned just above the composer, one row per take that is still working: avatars, the
  take's name, round, tests so far, and one line of what it is doing now. It moves. A row opens the
  inspector on that take (its rounds, its failing tests, its code). Each row has a menu with "Stop this
  take".
- **Stepping in.** Type `@` in the composer, or click any avatar anywhere, to address one agent. The
  message appears as your bubble marked "to Astra", and under it, as in Messages: "Delivered · Astra
  will read this at its next step", then "Read 11:02". Astra replies in the conversation and its row in
  the dock changes. This receipt is the signature detail of this direction. Get it right.
- **Effort.** In an agent's popover (click its avatar): a three-stop control, Light, Balanced, Deep, and
  under it "Applies from its next round."
- **Stop.** The composer's Stop opens a small popover in the page: "Stop everything? Finished takes are
  kept." with Stop and Cancel.
- **Outcome.** The run can finish while Leo watches, or he can let it. Sonnet (or Opus) posts the outcome
  with "Compare takes" (the inspector shows Take A and Take B summarised side by side) and Keep.
- Then the overnight request is the suggested reply, and Opus's offer has tokens for its limits (07:00,
  600, 3 rounds, what it must ask about) and "Start at 23:00" / "Start now". Either leads to `night`.

**night.** 01:38. The conversation is now a night: a moon beside it in the sidebar and "6 of 14 ready".
The middle shows the night's log grouped by hour, compact (`night.log`), and one pinned card that
summarises the run: Opus leading, the four teams as four rows, each package a small mark in its state,
the limits in one line (212 of 600 calls · until 07:00). A team row has Pause. The card has "Stop
everything". The message at 01:12 is the one that needs him: Sonnet's words, the six proposed lines of
`pyproject.toml` as code, and two buttons, "Allow these 6 lines" and "No, find another way". Answering
it changes the card. A note to Opus works as stepping in did before, with the same receipt.

**morning.** 07:12. Opus's morning message is the newest thing: the headline in large type, coverage
81.2% to 86.4%, 418 of 600 calls, finished at 05:12. Under it, three groups in this order: needs you
(`cli`, with the same two buttons), gave up (`units`: Sonnet's explanation, the two tests as code, and
"Work on it with Sonnet", "Send it back with a note", "Leave it for now"), ready (12, as a compact list
that opens to tests and coverage per package, each with Keep, and "Keep all 12" as the main action).
"Work on it with Sonnet" starts a new conversation in the sidebar, titled from `morning.next`, with the
context carried in as its first message and Sonnet alone in the cast: the loop closes where it began.

## Guard rails

- If a screen starts to look like a settings panel, turn the settings back into tokens in a sentence.
- The conversation must stay readable when a team is at work. Agents do not narrate every step in it.
  The dock carries the moment-to-moment state; the conversation carries what matters.
- At thumbnail size this direction reads as: a list on the left, one calm column of talk in the middle,
  a capsule at the bottom.
