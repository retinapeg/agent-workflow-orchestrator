# How a preview is built

You are building one of three interactive previews of a Mac app. Leo will open all three in one page,
play the same story in each, and choose a direction. Your preview is a design he can use with his hands,
not a picture and not production code. Read `kit/LEO.md` first: it says who he is and what failed.

## Files

Everything lives under the folder that holds `kit/`. Call that folder `<base>`. Write nothing outside it.

| Path | What it is |
|---|---|
| `kit/LEO.md` | Leo's words, the rejected screens, the study notes, Apple's rules |
| `kit/story.js` | The story every preview plays. Read all of it. Do not edit it. |
| `kit/hub.html` | The frame around the previews (switches, scaled window, shared avatars). Do not edit it. |
| `<id>/SPEC.md` | Your direction. Read all of it. |
| `<id>/module.html` | **Your work. The only file you write** (plus pictures and step files under `shots/<id>/`). |
| `dist/<id>.html` | Built from your module by `python3 kit/build.py <id>`. Never edit it by hand. |

## The loop

```
cd <base>
python3 kit/build.py <id>              # checks your module and writes dist/<id>.html
node kit/shot.mjs --port <your port> --profile <base>/profiles/<id> \
     --url file://<base>/dist/<id>.html --steps <base>/shots/<id>/steps.json --scheme dark
```

`shot.mjs` opens the built page in a private headless Chrome, runs your steps (go to a moment, click,
type, wait, save a picture) and prints any page error. **Read every picture you save** with the Read
tool. You cannot design what you have not looked at. Look in dark and in light (`--scheme light`).
Use only your own port and profile folder. `kit/shot.mjs` has its usage at the top.

Work in passes. A good order: the window shell and the `solo` moment; then `team`; then `night` and
`morning`; then `new`; then every control; then light appearance; then a final pass over all five
moments at once looking only for things that are ugly, cramped, misaligned or dead.

## What a module is

One file holding only `<style>` and `<script>` elements. No markup outside them: build your interface in
`mount`. Wrap each script in `(function () { ... })();`.

```html
<style>
  /* Your colours, in exactly this three-block shape, every name starting --<id>- */
  :root { --<id>-bg: #fff; --<id>-fg: #111; }
  @media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --<id>-bg: #1c1c1e; --<id>-fg: #f5f5f7; } }
  :root[data-theme="dark"] { --<id>-bg: #1c1c1e; --<id>-fg: #f5f5f7; }
  /* Every other selector starts with .k-<id> */
  .k-<id> { background: var(--<id>-bg); color: var(--<id>-fg); }
</style>
<script>
(function () {
  AWO.register({
    id: "<id>",
    name: "...",                      // one word, given in your SPEC
    centre: "...",                    // completes "<Name> puts ___ at the centre."
    idea: "...",                      // one plain sentence
    tries: { new: [...], solo: [...], team: [...], night: [...], morning: [...] },  // 2 to 4 short things per moment that really work in your preview, as instructions: "Click Astra's tile, then type to it"
    good: ["...", "...", "..."],      // three honest strengths, a short sentence each
    costs: ["...", "...", "..."],     // three honest costs
    mount(root, ctx) {
      // root is an empty <div class="k-<id>"> exactly 1280 by 800. Draw the whole app window inside it.
      // Return these two:
      return {
        scene(name, info) {},         // show that moment. info.from is the moment before; info.inApp is true when your own control asked for it
        destroy() {},                 // remove listeners you added outside root (timers from ctx stop by themselves)
      };
    },
  });
})();
</script>
```

`ctx` gives you:

| | |
|---|---|
| `ctx.scene` | the moment to show first: `new`, `solo`, `team`, `night` or `morning` |
| `ctx.story`, `ctx.agents`, `ctx.efforts`, `ctx.scenes` | everything in `kit/story.js` |
| `ctx.go(name)` | move to another moment, the way a person would from inside the app. The frame updates its switch and then calls your `scene(name, {from, inApp: true})` |
| `ctx.avatar(id, size)` | HTML for a model's round avatar (`opus`, `sonnet`, `haiku`, `astra`, `sol`, `you`). Use these everywhere so the three previews match. Their colours are also yours to use: `var(--ag-sonnet)`, `var(--ag-sonnet-ink)` and so on |
| `ctx.after(ms, fn)`, `ctx.every(ms, fn)`, `ctx.frame(fn)`, `ctx.cancel(id)` | timers. Use these, never `setTimeout`, `setInterval` or `requestAnimationFrame` directly: they stop when Leo switches away |
| `ctx.local(event)` | a pointer event's position in your 1280 by 800 space. The window is scaled to fit Leo's screen, so `clientX` is wrong for placing things |
| `ctx.rect(element)` | an element's box in your 1280 by 800 space. Use it to place popovers and menus |
| `ctx.scale()` | the current scale, for turning a drag distance into your space |
| `ctx.reduced` | true when the person asked for less motion: show end states, crossfade at most |

## Hard rules (the build checks most of them and prints ERROR)

1. Every CSS selector starts with `.k-<id>`. Colour names start `--<id>-`. Keyframe names start `<id>-`. Element ids, if any, start `<id>-`.
2. Nothing from the network: no fonts, scripts, images or stylesheets from anywhere. Icons are inline SVG you draw. Never emoji.
3. No `alert`, `confirm` or `prompt`. No `iframe`. No `position: fixed`. No `100vh` or `100vw`. No `localStorage`.
4. Text is the Mac's own: `font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", Helvetica, Arial, sans-serif`; code is `ui-monospace, "SF Mono", Menlo, monospace`.
5. Every colour comes from a `--<id>-` or `--ag-` variable, defined for light on `:root` and redefined in the two dark blocks. Design both appearances. Leo's Mac is in dark mode, so dark is seen first.
6. The window is 1280 by 800. Do not make it respond to the viewport. Inside it, long text wraps or scrolls in its own area; nothing is cut off or spills.
7. A preview starts the same way every time. Keep state in memory.

## The story and the five moments

`kit/story.js` is one piece of work that changes shape. Use its words, numbers, code and times as
written, so the three previews say the same thing. You choose what to show at each moment and how.

| Moment | What must be true on screen |
|---|---|
| `new` | A new window on the project `almanac`, before anything is asked. It must not be a heading over an empty box. It shows what the app already knows (`story.project.pulse`, `earlier`) in your direction's own way, and beginning is one obvious act. Starting from the "last import was slow" item, or typing, leads into `solo` (`ctx.go("solo")`). |
| `solo` | Everyday coding: Leo and Claude Sonnet, mid-conversation. The real change is readable (the `writer` diff at least), with what was checked. He can send the `--safe` follow-up or any text and get a believable reply. The request that outgrows one agent is reachable, and accepting Sonnet's offer leads into `team` as a visible transformation of the same work, not a jump to a different screen. |
| `team` | Opens mid-work at 11:01: the plan is written, three takes are being built and tested, a review has sent one back. Things move: time passes, a test count changes, a take finishes. The four controls below work. The run can reach its outcome (Take B chosen). The overnight request and Opus's offer are reachable and lead into `night`. |
| `night` | 01:38, mid-run: Opus leading four teams over 14 packages, each package with its state. The limits are visible (until 07:00, 600 model calls, 3 rounds, ask before `pyproject.toml`). The one thing waiting for Leo (`cli`) can be answered right there. He can step in: a note to the lead, pausing one team, stopping everything. |
| `morning` | 07:12: the headline, what is ready (12), what needs him (`cli`), what gave up and why (`units`), with the real reason and code. He can keep all, look at one, approve, send back. "Work on it with Sonnet" leads back to a direct conversation (`ctx.go("solo")` is acceptable, better is showing that conversation begin). |

**The four controls, each usable in `team`** (the data is in `story.scenes.team.controls`):
1. **Give a task to a chosen model**: change who reviews Take B, or hand the upgrade note to Haiku.
2. **Put one pattern inside another**: Take B is itself a pair (Sonnet builds, Haiku writes the tests). Show that nesting, and let Leo make or unmake one.
3. **Change effort**: raise Astra from Balanced to Deep. Say when it applies.
4. **Step in on one agent while it works**: send Astra the note about the dependency, see that it was delivered and read, and see Astra change course.

Also: stop one take; stop everything.

Be truthful about timing in the interface itself: a note to a working agent is read "at its next step",
a new effort setting applies "from its next round". Those are the real rules of the engine underneath.

## What "realistic and interactive" means here

- **Every visible control does something sensible.** If you draw it, it works: it opens, changes, sends,
  expands or navigates. If you cannot make it work, do not draw it. No dead buttons, no "coming soon".
- **Things happen without being asked.** Agents that are working show it: text arrives, counts climb,
  states change, on a believable rhythm (seconds, not milliseconds; never frantic). Use the story's own
  events. A moment that has finished playing rests in a complete, good-looking state.
- **Leo can type anything.** Scripted lines get their scripted reply. Anything else gets a short,
  sensible, in-character reply that fits the moment. Never an error, never silence.
- **It is one piece of work.** Moving from `solo` to `team` to `night` should feel like the same thing
  growing, with something on screen that persists through the change.
- **No tour, no labels explaining the design, no "demo" text inside the window.** The frame around the
  window says the data is invented. Inside, it is simply the app.

## Words

- Models are named as people say them: Claude Opus, Sonnet, Haiku; Codex Astra, Sol. Never `claude:sonnet`.
- Say take, change, keep, discard, ready, round. Use "branch" only where a real name is shown.
- No "orchestration", "workflow engine", "agent swarm config", "pipeline" as labels. Say what happens:
  "three try it separately", "the tests pick".
- Buttons say exactly what they do. Short sentences. No exclamation marks.

## The bar

It should be mistaken for a first-party Apple application on the current macOS, made for someone who
codes. Concretely:

- Follow the Apple notes in `kit/LEO.md`: sizes, spacing, toolbar rules, concentric corners, where
  translucency belongs. Draw the window's own top area: traffic lights (three 12-point circles), a
  toolbar without a background bar.
- Hierarchy through type size, weight and space. Few boxes, few borders. One tinted main action per view.
- Colour is quiet. The five model colours are the colour. Green and red only mean passed and failed, and
  never alone: pair them with a word or a mark.
- Code is beautiful: real monospace, comfortable line height, added and removed lines clearly different
  in both appearances by more than colour (a sign in the gutter), no rainbow highlighting.
- Motion explains: something grows from where it was pressed, a card moves to where it now lives.
- Avoid the look of generated design: gradient washes, glowing borders, cards with a coloured bar down
  the left edge, everything centred, the same rounded box repeated, emoji, decorative sparkles.

## When you finish

Run the build and make sure it prints `<id>: clean`. Then take a last set of pictures: all five moments
in dark, all five in light, into `shots/<id>/final-<moment>-<dark|light>.png`, and read each one.

Reply in under 200 words of plain text: the path of your module, what works at each moment, and anything
you know is weak or unfinished. Do not describe the design; it will be looked at.
