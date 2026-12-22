// Use real pointer and keyboard input, including hit testing. A hidden control,
// obstructed approval or clipped action must fail this exercise.
import { strict as assert } from "node:assert";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, folder, port, shots, request, teamRequest] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
const get = async (path) => (await fetch(url + "api/" + path)).json();
const version = await get("version");
const before = await get("runs");
assert.equal(before.root, join(folder, "runs"));
assert.deepEqual(before.runs, []);
const models = (await get("models")).registry;
for (const tool of models.providers.filter((item) => item.used)) {
  assert.equal(tool.path, join(folder, "bin", tool.id));
}
assert.ok(models.models.some((item) => item.id === "codex:fixture"));
const calls = () => existsSync(join(folder, "dispatches")) ?
  readFileSync(join(folder, "dispatches"), "utf8").trim().split("\n").length : 0;
if (shots) mkdirSync(shots, { recursive: true });
const page = await launch({profile: join(folder, "chrome"), port: Number(port)});
const q = JSON.stringify;
const prompt = "[data-el=input]";
const action = (name) => `[data-do="${name}"]:enabled`;
const item = (selector) => `[...document.querySelectorAll(${q(selector)})].find(el=>el.getClientRects().length)`;
const shown = (s) => page.eval(`Boolean(${item(s)})`);
const text = (s) => page.eval(`${item(s)}?.innerText || ""`);
const has = (s, value) => until(async () => (await text(s)).includes(value), s + " containing " + value);
const visible = (s) => until(() => shown(s), s);
const run = () => page.eval("decodeURIComponent(location.hash.slice(1))");
const main = ".chat-thread";
async function until(test, title, timeout = 16000) {
  const end = Date.now() + timeout;
  do {
    if (await test()) return;
    await sleep(100);
  } while (Date.now() < end);
  throw new Error("Timed out waiting for " + title);
}
async function resize(width, height, scheme = "dark") {
  await page.send("Emulation.setDeviceMetricsOverride", {width,height,deviceScaleFactor:1,mobile:false});
  await page.send("Emulation.setEmulatedMedia", {features:[{name:"prefers-color-scheme",value:scheme}]});
  await sleep(200);
}
async function shot(name) {
  console.log("Checking " + name);
  await sleep(230);
  if (shots) await page.shot(join(shots, name + ".png"));
}
async function click(s) {
  await visible(s);
  await page.eval(item(s) + ".scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'})");
  await sleep(120);
  const at = await page.eval(`(()=>{
    const el=${item(s)}, r=el.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
    const top=document.elementFromPoint(x,y);
    return el.contains(top) ? {x,y} : {blocked:top?.outerHTML.slice(0,140) || "outside", x,y};
  })()`);
  assert.ok(!at.blocked, `${s} blocked ${q(at)}`);
  await page.send("Input.dispatchMouseEvent", {type:"mouseMoved",...at});
  for (const type of ["mousePressed","mouseReleased"]) {
    await page.send("Input.dispatchMouseEvent", {type, ...at, button:"left", clickCount:1});
  }
  await sleep(160);
}
const press = (name) => click(action(name));
const insert = (text) => page.send("Input.insertText", {text});
async function key(key, modifiers = 0) {
  const code = {Enter:13, Escape:27, Backspace:8, a:65}[key];
  const info = {key, code: key === "a" ? "KeyA" : key, windowsVirtualKeyCode:code, modifiers};
  await page.send("Input.dispatchKeyEvent", {type:"keyDown", ...info,
    ...(key === "Enter" ? {text:"\r", unmodifiedText:"\r"} : {}),
    ...(key === "a" ? {commands:["selectAll"]} : {})});
  await page.send("Input.dispatchKeyEvent", {type:"keyUp", ...info});
  await sleep(150);
}
async function replace(s, value) {
  await click(s);
  await key("a", 4);
  if (value) await insert(value);
  else await key("Backspace");
  assert.equal(await page.eval(item(s) + ".value"), value);
}
async function submit(value) {
  await click(prompt);
  await insert(value);
  await key("Enter");
}
async function folderNamed(name) {
  await press("add-project");
  await click("[aria-label='Project folder']");
  await insert(join(folder, name));
  await key("Enter");
  await until(async () => await shown(action("reset-project")) || await shown(`.chat-project[data-path$="/${name}"].is-here`), "selected " + name);
}

const advice = "Make an unrelated change first.";
function previousAsk(name, goal) {
  const log = join(before.root, name);
  const time = new Date().toISOString();
  mkdirSync(log);
  const saved = [
    {kind:"run_started", agent:"run", mode:"ask", question:goal, cwd:join(folder,"project")},
    {kind:"agent_started", agent:"solo", provider:"claude", model:"fixture", access:"read", task:goal},
    {kind:"agent_finished", agent:"solo", ok:true, text:advice, session:"old-session"},
    {kind:"run_finished", agent:"run", ok:true},
  ].map((event,i) => JSON.stringify({...event, time, seq:i+1}) + "\n").join("");
  const file = join(log,"events.jsonl");
  writeFileSync(file, saved);
  return () => assert.equal(readFileSync(file,"utf8"),saved);
}

try {
  await page.goto(url);
  await resize(1280, 820, "light");
  await visible(".chat-welcome");
  const header = await text("[data-el=version]");
  assert.ok(header.includes(version.commit), header);
  assert.equal(header.includes("modified"), version.dirty === true);
  console.log("Stage version", header, version.python_source_sha256);
  assert.ok(!await shown(".st-surface"));
  await shot("welcome-light");
  await resize(860,851);
  await press("expand");
  await click(prompt);
  await insert("Line one.");
  await key("Enter", 8);
  await insert("Line two.");
  assert.equal(await page.eval(item(prompt) + ".value"), "Line one.\nLine two.");
  await shot("expanded");
  await key("Escape");
  await replace(prompt, request);
  await key("Enter");
  await visible(".chat-plan");
  assert.ok(!await shown(action("start")));
  await shot("needs-project");
  await folderNamed("other");
  await has(main, "Add a test command");
  assert.ok(!await shown(action("start")));
  await press("edit-checks");
  await replace("[name=command]", "unit=echo not-for-the-calendar-project\nstyle=git diff --check");
  await press("apply");
  await visible(action("start"));
  assert.equal(await page.eval("document.querySelectorAll('.chat-plan .chat-command').length"), 2);
  await has(".chat-plan","git diff --check");
  await shot("manual-check");
  // Adding another project keeps the existing plan in its own draft.
  await folderNamed("project");
  await visible(".chat-welcome");
  await press("open-draft");
  await visible(action("start"));
  assert.ok((await text(".chat-plan")).includes("not-for-the-calendar-project"));
  const approval = () => page.eval(item(action("start")) + "?.dataset.revision");
  const otherApproval = await approval();
  await click('.chat-project[data-path$="/project"]');
  await press("reset-project");
  // The old approval can remain in the DOM until the next frame. Wait for
  // the selected project to change before checking its new proposal.
  await visible('.chat-project[data-path$="/project"].is-here');
  await visible(action("start"));
  assert.notEqual(await approval(), otherApproval);
  const plan = await text(".chat-plan");
  for (const part of ["Implement","Review","3 calls","5 min","$0.30","unittest"]) {
    assert.ok(plan.includes(part), part + " missing in " + plan);
  }
  assert.ok(!plan.includes("not-for-the-calendar-project"));
  await shot("proposal");
  // A pasted qualifier cannot launch an older revision as a slash command.
  await submit("/start only after another review");
  assert.equal(await page.eval(item(prompt) + ".value"), "/start only after another review");
  assert.equal(calls(), 0);
  await replace(prompt, "");
  await resize(860,560);
  await shot("proposal-small");
  await press("view");
  await visible(".st-surface");
  await visible(action("load-flow"));
  await press("limits");
  const usd = ".st-pop [name=usd]";
  await click(usd);
  await key("a", 4);
  await page.send("Input.dispatchKeyEvent", {type:"keyDown", key:"-", code:"Minus", text:"-", windowsVirtualKeyCode:189});
  await page.send("Input.dispatchKeyEvent", {type:"keyUp", key:"-", code:"Minus", windowsVirtualKeyCode:189});
  assert.equal(await page.eval(item(usd) + ".validity.badInput"), true);
  await key("Escape");
  assert.ok(await shown(usd));
  await press("validate");
  assert.ok(!await shown(action("start")));
  await replace(usd, "0.30");
  await replace(".st-pop [name=calls]", "0");
  assert.ok(!await shown(action("start")));
  await press("validate");
  assert.ok(await shown(".st-pop [name=calls]"));
  await replace(".st-pop [name=calls]", "3");
  await press("apply");
  await visible(action("start"));
  await shot("advanced-small");
  await click('[data-do=mode][data-mode=direct]');
  await has(".st-sheet", "no dollar limit");
  await key("Escape");
  await press("view");
  await has(".chat-plan", "$0.30");
  await resize(1280,820,"light");
  await shot("proposal-light");
  assert.equal(calls(), 0);
  assert.deepEqual((await get("runs")).runs, []);
  await press("start");
  await until(() => existsSync(join(folder, "repair")), "the repair");
  await has(main, "Repairing");
  await visible(action("pause"));
  const workflow = await run();
  assert.ok(workflow);
  await shot("repair");
  await submit("Check the century rule.");
  await has(main, "Steering note");
  // A request about the run itself is declined in one sentence, and no agent receives it.
  await submit("upgrade to smarter models");
  await has(main, "This plan cannot be changed that way");
  await submit("set effort to high");
  await has(main, "so this was not sent.");
  await has(main, "Send it to the agents as a note");
  await shot("not-sent");
  assert.equal(readFileSync(join(folder, "runs", workflow, "inbox.jsonl"), "utf8").trim().split("\n").length, 1);
  await press("pause");
  await has(main, "Pausing");
  await shot("pausing");
  writeFileSync(join(folder,"release"), "");
  await visible(action("resume"));
  await has(main, "Paused");
  assert.equal(calls(), 2);
  assert.ok(!await shown(action("keep")));
  await shot("paused");
  await press("resume");
  await click(".st-pop [data-do=apply]");
  await has(main, "Resumed from checkpoint");
  await visible(action("keep"));
  assert.equal(await run(), workflow);
  assert.equal(calls(), 3);
  await has(".chat-result", "4 tests passed");
  await has(main, "Replied to your note");
  await has(main, "Compared 800 years.");
  await shot("result-light");
  await resize(860,851);
  await shot("result");
  const timeline = await text(main);
  for (const part of ["Failed","passed","Independent review","Ready to accept","calendar_math.py"]) {
    assert.ok(timeline.includes(part), part + " missing in " + timeline);
  }
  await press("summary");
  await has(".st-sheet","review");
  await shot("summary");
  await key("Escape");
  await press("change");
  await has(".st-sheet","year % 400");
  await shot("changes");
  await key("Escape");
  await press("keep");
  await has(".st-sheet","calendar_math.py");
  await shot("scope-approval");
  await click(".st-sheet [data-do=approve-scope]");
  await has(main,"Changes accepted");
  await submit("Why did the check fail?");
  await has(".st-icard","Evidence");
  assert.equal(await run(), workflow);
  await has(".st-icard .st-icard-b", "1900 is not a leap year");
  await has(".st-icard .st-icard-b", "4 tests passed");
  await shot("evidence");
  await click(".st-icard [data-open=tests]");
  await has(".chat-event.is-fail details[open] pre", "1900 is not a leap year");
  await shot("failure-evidence");
  if (await shown(action("latest"))) await press("latest");
  assert.equal(calls(), 3);

  await press("rename-open");
  await insert("Calendar patch");
  await key("Enter");
  await has(".chat-groups","Calendar patch");
  await press("session-menu");
  await click(".st-pop [data-do=pin]");
  await has(".chat-groups","Pinned");
  await press("history");
  await replace("[data-el=hsearch]", "calendar patch");
  await has(".st-hlist","Calendar patch");
  await shot("history");
  await key("Escape");
  for (const panel of ["queue", "usage"]) {
    await press("open-" + panel);
    await visible(".st-sheet");
    await shot(panel);
    await key("Escape");
  }
  await press("new");
  await submit("Explain how leap years work in this code using Codex. Do not edit anything.");
  await has(main, "Read-only question");
  await visible(action("start"));
  await shot("question");
  await click(prompt);
  await insert("Pending text");
  assert.ok(!await shown(action("start")));
  await click(".chat-groups [data-do=open-run]");
  await press("open-draft");
  assert.equal(await page.eval(item(prompt) + ".value"),"Pending text");
  await replace(prompt, "");
  assert.equal(calls(), 3);
  await press("start");
  await has(".chat-answer","checks divisibility");
  const ask = await run();
  assert.notEqual(ask,workflow);
  await press("new");
  await click(prompt);
  await insert("Keep this request while I continue the other one");
  await click(`.chat-groups [data-do=open-run][data-name="${ask}"]`);
  await has(".chat-answer","checks divisibility");
  await submit("And what happens in 2000?");
  await has(main,"Continue this conversation");
  assert.equal(calls(), 4);
  await press("start");
  await has(main, "A multiple of 400");
  await has(main, "checks divisibility");
  assert.equal(calls(), 5);
  const continued = await run();
  await click('.chat-draft[title^="Keep this request"]');
  assert.ok((await page.eval(item(prompt) + ".value")).startsWith("Keep this request"));
  await press("more");
  await click(".st-pop [data-do=discard]");
  await click(".st-pop [data-do=cancel]");
  assert.ok((await page.eval(item(prompt) + ".value")).startsWith("Keep this request"));
  await press("more");
  await click(".st-pop [data-do=discard]");
  await click(".st-pop [data-do=confirm]");
  assert.equal(await page.eval(item(prompt) + ".value"), "");
  assert.ok(!await shown('.chat-draft[title^="Keep this request"]'));
  assert.ok(await shown(".chat-draft"));
  await click(`.chat-groups [data-do=open-run][data-name="${continued}"]`);
  assert.notEqual(continued,ask);
  await page.goto(url + "#" + encodeURIComponent(continued));
  await has(main, "A multiple of 400");
  await has(main, "checks divisibility");
  await has(".chat-answer li strong", "400");
  await has(".chat-answer pre", "leap(2000)");
  await shot("continued");
  await press("new");
  await submit("Explain the slow example in this code using Codex. Do not edit anything.");
  await has(main,"Read-only question");
  await press("start");
  await until(() => existsSync(join(folder, "slow")), "stop example");
  assert.ok(!await shown(action("pause")));
  await press("stop");
  await click(".st-pop [data-do=yes]");
  await has(".chat-result", "Stopped");
  await has(".chat-result", "Cost unknown");
  assert.ok(!(await text(".chat-result")).includes("0 calls"));
  await shot("stopped");
  assert.equal(calls(), 6);
  assert.deepEqual(page.errors(), []);

  // A passing test suite cannot override the reviewer's concrete counterexample.
  writeFileSync(join(folder,"negative-review"), "");
  await press("new");
  await submit("Add a century helper in calendar_math.py. Use Codex to implement and Claude for independent review. Allow 2 calls, zero repairs and zero retries.");
  await visible(action("start"));
  await press("start");
  await has(main, "Requested changes");
  await has(".chat-event.is-fail p", "1990");
  await has(main, "4 tests passed");
  await has(".chat-result", "Failed");
  await has(".chat-result", "The reviewer refused the change: The helper incorrectly treats 1990");
  await has(".chat-result", "It stopped at the review step, on commit ");
  assert.ok(!await shown(action("keep")));
  assert.ok(!await shown(action("resume")));
  assert.equal(calls(), 8);
  await shot("review-findings");
  const rejected = await run();
  await submit("Why did the reviewer reject this change?");
  await has(".st-icard .st-icard-b", "1990");
  await click(".st-icard [data-open=step-evidence]");
  await has(".chat-event.is-fail details[open] pre", "The leap year rule is correct.");
  await has(".chat-event.is-fail details[open] pre", "1990");
  assert.equal(await run(), rejected);
  assert.equal(calls(), 8);
  await shot("review-evidence");

  // Refine one objective, ask about its budget locally and replace it explicitly.
  await resize(1280,820);
  await press("new");
  const original = "Add a button. Use Claude only. No retries. Limit to 4 calls and $0.30.";
  await submit(original);
  await has(".chat-plan","4 calls");
  await visible(action("start"));
  const initial = await page.eval(item(action("start")) + ".dataset.revision");
  await submit("Also update README.md.");
  await visible(".chat-request");
  await visible(action("start"));
  await click(".chat-request summary");
  await has(".chat-request pre", original + "\n\nAlso update README.md.");
  assert.equal(await page.eval("document.querySelectorAll('.chat-prompt').length"), 2);
  await submit("Do not change the API.");
  await has(".chat-request pre", "Do not change the API.");
  await visible(action("start"));
  await submit("Actually just two calls.");
  await has(".chat-plan","2 calls");
  await has(".chat-plan","0 provider retries");
  await has(".chat-plan","$0.30");
  await has(".chat-plan","Claude");
  await visible(action("start"));
  const revised = await approval();
  assert.notEqual(revised, initial);
  await submit("How much will this cost?");
  await has(".st-icard", "Current proposal");
  await has(".st-icard", "2 calls");
  assert.equal(await approval(), revised);
  await shot("refined");
  await press("edit-request");
  assert.equal(await page.eval(item(prompt) + ".value"), original + "\n\nAlso update README.md.\n\nDo not change the API.");
  await replace(prompt, "");
  assert.ok(!await shown(action("start")));
  await press("cancel-edit");
  assert.equal(await approval(), revised);
  await press("edit-request");
  await replace(prompt, "Change the button label.");
  await key("Enter");
  await visible(action("start"));
  assert.equal(await page.eval("document.querySelector('.chat-request pre').textContent"),"Change the button label.");
  await has(".chat-plan", "2 calls");
  await has(".chat-plan", "$0.30");
  await shot("edited");
  await submit("Do not edit anything. Just explain the code.");
  await has(".st-icard","no dollar limit");
  assert.ok(!await shown(action("start")));
  await press("new");
  await submit("Add a button.");
  await visible(action("start"));
  await press("view");
  await press("zoom-out");
  await press("fit");
  await click(".st-n[data-id='step:build']");
  await visible(".st-ins [name=model]");
  await shot("advanced-inspector");
  await key("Escape");
  await press("more");
  await click(".st-pop [data-do=models]");
  await has(".st-sheet","codex:fixture");
  await shot("models");
  await key("Escape");
  await press("view");
  await submit("Do not edit anything. Explain the code.");
  await has(".chat-plan","Read-only question");
  assert.ok(!(await text(".chat-plan")).includes("Implement"));
  await submit("Also explain the tests.");
  await visible(action("start"));
  if (!await shown(".chat-request[open]")) await click(".chat-request summary");
  await visible(".chat-request[open] pre");
  await has(".chat-request pre", "Explain the code.\n\nAlso explain the tests.");
  await press("new");
  await press("project");
  await click('.st-pop [data-do=choose][data-path=""]');
  await submit("Fix a bug in project.");
  await has(".chat-plan", "Choose a Git project");
  assert.ok(!await shown(action("start")));
  await resize(710,670,"light");
  await press("sidebar");
  await shot("narrow-sidebar");
  await click('.chat-project[data-path$="/other"]');
  await has(".chat-plan", "Add a test command");
  await press("edit-checks");
  await replace("[name=command]", "git diff --check");
  await press("apply");
  await visible(action("start"));
  await resize(975,750);
  await shot("manual-ready");
  assert.equal(calls(), 8);
  assert.deepEqual(page.errors(), []);

  // Only the throwaway second project moves. Old approval must fail and require a new click.
  const prior = await approval();
  execFileSync("git", ["-C", join(folder,"other"), "-c", "user.name=Test", "-c",
    "user.email=test@localhost", "commit", "-qm", "new base", "--allow-empty"]);
  await press("start");
  await has(".chat-plan","The project moved");
  await visible(action("start"));
  assert.notEqual(await approval(), prior);
  await shot("stale");
  // Reusing a commit on another branch must invalidate the old approval too.
  const moved = await approval();
  execFileSync("git", ["-C", join(folder,"other"), "checkout", "-qb", "different"]);
  await press("start");
  await has(".chat-plan","The checkout changed from main to different");
  await has(".chat-plan","different is checked out, not main.");
  await visible(action("start"));
  assert.notEqual(await approval(), moved);
  await shot("switched-branch");
  assert.equal(calls(), 8);
  // Browser fallback for the native folder picker. An ordinary directory stays ordinary.
  const plain = "Desktop/Notes & experiments";
  mkdirSync(join(folder, plain), {recursive:true});
  await press("new");
  await replace(prompt, "Unsent in other");
  await folderNamed(plain);
  await has(".chat-welcome", "read-only");
  await click('.chat-draft[title^="Unsent in other"]');
  assert.equal(await page.eval(item(prompt) + ".value"), "Unsent in other");
  await press("new");
  await click('.chat-project[data-path$="/Notes & experiments"]');
  await has(".chat-welcome", "read-only");
  await page.send("Page.reload", {ignoreCache:true});
  await has(".chat-welcome", "read-only");
  await submit("Fix a bug in main.py.");
  await has(main, "Git project");
  assert.ok(!await shown(action("start")));
  await shot("folder-protection");
  await submit("Explain the files in this folder.");
  await has(".chat-plan", "Read-only question");
  await has(".chat-plan", "Notes & experiments");
  await visible(action("start"));
  await shot("folder-question");
  assert.equal(calls(), 8);
  assert.deepEqual(readdirSync(join(folder, plain)), []);
  // A previously misrouted question can be recovered without resuming its
  // read-only session or promoting the model's suggested work to instructions.
  const previous = "previous-ask-example";
  const goal = "Let’s get a useable version of the demo running.";
  const assertPreviousIntact = previousAsk(previous, goal);
  await page.goto(url + "#" + previous);
  await page.send("Page.reload", {ignoreCache:true});
  await has(".chat-answer",advice);
  await visible(action("plan-work"));
  await shot("recover-work");
  await replace(prompt,"Keep my unsent message");
  await press("plan-work");
  assert.equal(await page.eval(item(prompt) + ".value"), "Keep my unsent message");
  assert.equal(await run(), previous);
  await replace(prompt,"");
  await press("plan-work");
  await visible(action("start"));
  await has(".chat-prompt",goal);
  for (const label of ["Implement", "Review", "unittest", "Approve & run"]) {
    await has(".chat-plan",label);
  }
  assert.ok(!(await text(main)).includes(advice));
  await shot("recovered-proposal");
  await click(`.chat-groups [data-do=open-run][data-name="${previous}"]`);
  await visible(action("plan-work"));
  await submit("Go ahead.");
  await visible(action("start"));
  await has(".chat-prompt",goal);
  assert.ok(!(await text(main)).includes(advice));
  assert.equal(calls(), 8);
  await press("new");
  await click('.chat-project[data-path$="/project"]');
  await submit("Please get this up and running.");
  await has(".chat-plan","Approve & run");
  await visible(action("start"));
  assert.equal(calls(), 8);
  assertPreviousIntact();

  // Each recovery route must yield the same checked graph as a new request.
  // A repeat of the old read-only proposal would spend a call without doing the work.
  const teamAsk = "previous-team-example";
  const assertTeamAskIntact = previousAsk(teamAsk, teamRequest);
  const runNames = async () => (await get("runs")).runs.map(r => r.name).sort();
  const existingRuns = await runNames();
  const project = join(folder,"project");
  const base = execFileSync("git",["-C",project,"rev-parse","HEAD"],{encoding:"utf8"}).trim();
  async function teamPreview() {
    await visible(action("start"));
    assert.equal(await text(".chat-prompt"),teamRequest);
    assert.match(await text(".chat-plan .chat-heading"),/Engineering team|Proposed changes/i);
    assert.equal(await page.eval(item(".chat-plan .chat-repo") + ".title"),project);
    await has(".chat-plan .chat-repo",base.slice(0,8));
    await has(".chat-plan .chat-command","unittest");
    await has(".chat-plan","2 builders");
    await has(action("start"),"Approve & run");
    const roles = await page.eval(`[...document.querySelectorAll(".chat-plan .chat-roles > div")]
      .map(row => [row.querySelector("dt").textContent, row.querySelector("dd").textContent])`);
    const providers = role => roles.filter(([name]) => role.test(name))
      .flatMap(([,who]) => who.match(/Claude|Codex/g) || []);
    assert.ok(providers(/plan/i).length, q(roles));
    assert.ok(roles.some(([name]) => /merge/i.test(name)), q(roles));
    const writers = providers(/implement|build/i), reviewers = providers(/review/i);
    assert.ok(writers.length && reviewers.some(r => !writers.includes(r)), q(roles));
    assert.ok(!(await text(main)).includes(advice));
    assert.doesNotMatch(await text(main), /old-session|Continue this conversation|Read-only question/);
    assert.equal(calls(),8);
    const revision = await approval();
    assert.match(revision,/^rev-[a-f0-9]+$/);
    return revision;
  }
  await press("new");
  await click('.chat-project[data-path$="/project"]');
  await submit(teamRequest);
  const freshTeam = await teamPreview();
  await shot("engineering-team");
  await page.goto(url + "#" + teamAsk);
  await page.send("Page.reload", {ignoreCache:true});
  await has(".chat-answer",advice);
  await visible(action("plan-work"));
  await shot("recover-team");
  await replace(prompt,"Unsent team follow-up");
  await press("plan-work");
  assert.equal(await page.eval(item(prompt) + ".value"),"Unsent team follow-up");
  await replace(prompt,"");
  await press("plan-work");
  assert.equal(await teamPreview(),freshTeam);
  await shot("recovered-team");
  for (const path of ["follow-up","menu"]) {
    await click(`.chat-groups [data-do=open-run][data-name="${teamAsk}"]`);
    await visible(action("plan-work"));
    if (path === "follow-up") await submit("Go ahead.");
    else {
      await press("more");
      await click(".st-pop [data-do=again]");
    }
    assert.equal(await teamPreview(),freshTeam,path);
  }
  assertTeamAskIntact();
  assert.deepEqual(await runNames(),existingRuns);
  assert.equal(calls(),8);

  // A mixed repository administration request must stop before dispatch.
  await press("new");
  await click('.chat-project[data-path$="/project"]');
  await submit("Get the demo working and merge all branches into main. Review and merge open PRs.");
  await has(".st-icard","Stage cannot merge");
  assert.equal(await shown(action("start")),false);
  await has(".st-icard","Preview local work only");
  await shot("branch-request");
  await replace(prompt,"An unsent detail");
  await press("clarify-choice");
  assert.equal(await page.eval(item(prompt) + ".value"),"An unsent detail");
  assert.equal(await shown(action("start")),false);
  await replace(prompt,"");
  await press("clarify-choice");
  await visible(action("start"));
  await has(".chat-plan","Approve & run");
  const localPlan = await page.eval(item(".chat-plan .chat-request pre") + "?.textContent");
  assert.equal(localPlan,"Get the demo working");
  assert.equal(calls(),8);
  await shot("local-only");
  // A real command runs without approvals for any agent or changes to the project.
  await press("new");
  await click('.chat-project[data-path$="/project"]');
  await submit("Run the tests.");
  await visible(action("start"));
  await has(".chat-plan","No model calls");
  await press("edit-checks");
  await replace("[name=command]", "git diff --check");
  assert.equal(await shown(action("start")),false);
  await click(prompt);
  assert.equal(await page.eval(item("[name=command]") + ".value"), "git diff --check");
  await press("discard");
  await visible(action("start"));
  await submit("Set the time limit to 11 minutes.");
  await has(".chat-plan","11 min");
  await visible(action("start"));
  await shot("checks-plan");
  await press("start");
  await has(".chat-result","Checks passed");
  await has(".chat-result","4 tests passed");
  assert.equal(await shown(action("keep")),false);
  assert.equal(calls(),8);
  await shot("checks-passed");

  const another = join(folder,"other");
  mkdirSync(join(another,"tests"));
  writeFileSync(join(another,"tests","test_example.py"),
    "import unittest\nclass KnownFailure(unittest.TestCase):\n    def test_math(self): self.assertEqual(2, 3)\n");
  execFileSync("git", ["-C", another, "add", "tests"]);
  execFileSync("git", ["-C", another, "-c", "user.name=Test", "-c",
    "user.email=test@localhost", "commit", "-qm", "failing example"]);
  await press("new");
  await click('.chat-project[data-path$="/other"]');
  await submit("Test it out and see what fails.");
  await visible(action("start"));
  await has(".chat-plan","No model calls");
  await press("start");
  await has(".chat-result","Checks failed");
  await visible(action("preview-fix"));
  await shot("checks-failed");
  await press("preview-fix");
  await has(".chat-plan","This new task can edit code");
  await has(".chat-plan","different");
  await visible(action("start"));
  await shot("fix-plan");
  assert.equal(calls(),8);
  // Replay an older no-op builder with more failures than fit in the example list.
  const unchanged = "unchanged-example";
  const replay = join(before.root,unchanged);
  const time = new Date().toISOString();
  const build = {step:"build",type:"build",lane:"b1",visit:1};
  const failures = Object.fromEntries(Array.from({length:23},(_,i)=>["test_"+i,"assert"]));
  const detail = "23 failed, 211 passed";
  const earlier = JSON.parse(readFileSync(join(before.root,workflow.replace(/^run\//,""),"events.jsonl"),"utf8").split("\n")[0]);
  const task = "Get the demo running and get all branches merged into main and review and merge all PRs if safe.";
  const spec = {...earlier.spec, task};
  const command = spec.nodes.find(node=>node.kind==="check").command;
  const record = [
    {kind:"run_started",mode:"flow",task,spec,repo:project,base,destination:earlier.destination},
    {kind:"note",what:"baseline",name:"tests",command,status:"FAIL",revision:base,failures,message:"Before building · "+detail},
    {kind:"step_started",...build},
    {kind:"agent_started",...build,agent:"worker",provider:"codex",model:"fixture"},
    {kind:"agent_finished",agent:"worker",ok:true,text:"The demo passed elsewhere."},
    {kind:"note",...build,what:"scope",before:base,revision:base,paths:[],message:"Changed in "+base.slice(0,8)+" · []"},
    {kind:"step_finished",...build,outcome:"pass",detail:"0 file(s) changed"},
    {kind:"check",name:"b1.tests",step:"tests",lane:"b1",status:"FAIL",command,revision:base,detail,
      baseline:{revision:base,status:"FAIL",detail},existing:Object.keys(failures).slice(0,20),
      repair_blocked:"the same tests already fail on the original revision"},
    {kind:"run_finished",ok:false,state:"failed",gates:{tests:"fail",review:"not run"},reason:detail,resumable:true,calls:1,cost_usd:null},
  ].map((event,i) => JSON.stringify({agent:"run",...event, time, seq:i+1}) + "\n").join("");
  mkdirSync(replay);
  writeFileSync(join(replay,"events.jsonl"),record);
  await resize(860,851);
  await page.goto(url + "#" + unchanged);
  await page.send("Page.reload",{ignoreCache:true});
  await has(".chat-result","No files changed, so 23 tests still fail on main");
  await has(".chat-result","Review · not run");
  await has(".chat-result","Nothing in this run has changed since it stopped.");
  assert.doesNotMatch(await text(main),/Changed in|Updated the code|Changes accepted|Accept changes/);
  assert.ok(!(await shown(action("keep"))));
  await shot("unchanged");
  await submit("What changed?");
  await has(".st-icard .st-icard-b","No files changed");
  await has(".st-icard .st-icard-b","Review did not run");
  await replace(prompt,"Unsent follow-up");
  await press("preview-local");
  assert.equal(await page.eval(item(prompt) + ".value"),"Unsent follow-up");
  await replace(prompt,"");
  await press("preview-local");
  await has(".chat-plan","The original checks already failed");
  await has(".chat-plan",command);
  await has(".chat-plan",base.slice(0,8));
  await visible(action("start"));
  assert.match(await text(main),/Get the demo running/);
  assert.doesNotMatch(await text(main),/branches merged|merge all PRs/);
  await shot("local-recovery");
  assert.equal(readFileSync(join(replay,"events.jsonl"),"utf8"),record);
  assert.equal(calls(),8);
  // The approved checkout can advance while the user reads an automatic plan.
  // If an extra suite appears, the new approval must include it without running anything.
  await press("new");
  await click('.chat-project[data-path$="/other"]');
  await submit("Run the tests.");
  await visible(action("start"));
  await submit("Run the tests.");
  await visible(action("start"));
  const previousApproval = await approval();
  const oldCommands = await text(".chat-plan");
  assert.match(oldCommands,/unittest/);
  assert.doesNotMatch(oldCommands,/npm/);
  writeFileSync(join(another,"package.json"),JSON.stringify({scripts:{test:"node --test"}}));
  execFileSync("git",["-C",another,"add","package.json"]);
  execFileSync("git",["-C",another,"-c","user.name=Test","-c","user.email=test@localhost",
    "commit","-qm","A frontend now also needs checking"]);
  await press("start");
  await has(".chat-plan","The project moved");
  await visible(action("start"));
  assert.notEqual(await approval(),previousApproval);
  const revisedChecks = await text(".chat-plan");
  for (const item of ["unittest","npm test --silent","No model calls"]) assert.ok(revisedChecks.includes(item),revisedChecks);
  assert.equal(calls(),8);
  await shot("new-suite");
  // Converting this diagnostic to a build must retain the origin of those
  // commands. The task needs a fresh approval, including the newest suite.
  writeFileSync(join(another,"go.mod"),"module example.invalid/service\n");
  execFileSync("git",["-C",another,"add","go.mod"]);
  execFileSync("git",["-C",another,"-c","user.name=Test","-c","user.email=test@localhost",
    "commit","-qm","An additional service"]);
  await submit("Fix the demo.");
  await has(".chat-plan","go test ./...");
  await visible(action("start"));
  for (const item of ["unittest","npm test --silent","Review","Implement"]) await has(".chat-plan",item);
  assert.equal(calls(),8);
  await shot("new-suite-build");
  // Chromium logs a network error for the expected refusal of the stale POST.
  assert.ok(page.errors().length <= 3 && page.errors().every((e) => /Failed to load resource.*400/.test(e)), q(page.errors()));
  console.log("Chrome passed conversation, approval, repair, steering, pause, resume, review rejection, acceptance, history, Stop, edits, Advanced and stale approval.");
} catch (error) {
  await shot("failure");
  console.error((await page.eval("document.body.innerText")).slice(-2200), page.errors());
  throw error;
} finally {
  await page.close();
}
