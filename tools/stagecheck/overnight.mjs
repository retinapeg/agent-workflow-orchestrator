// The two moments of an overnight run at which someone looks at the page. In the evening the
// sentence is typed and the plan approved. In the morning the app is opened and read.
import { strict as assert } from "node:assert";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, folder, port, shots, part] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
if (shots) mkdirSync(shots, { recursive: true });
const page = await launch({ profile: join(folder, "chrome-" + part), port: Number(port) });
const q = JSON.stringify;
const item = (s) => `[...document.querySelectorAll(${q(s)})].find(el=>el.getClientRects().length)`;
const action = (name) => `[data-do="${name}"]:enabled`;
const shown = (s) => page.eval(`Boolean(${item(s)})`);
const text = (s) => page.eval(`${item(s)}?.innerText || ""`);

async function until(test, title, timeout = 16000) {
  const end = Date.now() + timeout;
  do {
    if (await test()) return;
    await sleep(100);
  } while (Date.now() < end);
  throw new Error(`Timed out waiting for ${title}. The page shows:\n${await text("body")}`);
}
const visible = (s, timeout) => until(() => shown(s), s, timeout);
const has = (value, timeout, where = "body") =>
  until(async () => (await text(where)).includes(value), q(value), timeout);
async function click(s) {
  await visible(s);
  await page.eval(item(s) + ".scrollIntoView({block:'nearest',behavior:'instant'})");
  await sleep(120);
  const at = await page.eval(`(()=>{
    const el=${item(s)}, r=el.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
    const top=document.elementFromPoint(x,y);
    return el.contains(top) ? {x,y} : {blocked:top?.outerHTML.slice(0,140) || "outside"};
  })()`);
  assert.ok(!at.blocked, `${s} blocked ${q(at)}`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await page.send("Input.dispatchMouseEvent", { type, ...at, button: "left", clickCount: 1 });
  }
  await sleep(160);
}
async function enter(words) {
  await page.send("Input.insertText", { text: words });
  const key = { key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...key, text: "\r" });
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...key });
  await sleep(150);
}
async function shot(name) {
  console.log("Checking " + name);
  await sleep(230);
  if (shots) await page.shot(join(shots, name + ".png"));
}

async function evening() {
  await click(action("new"));
  await click(action("add-project"));
  await click("[aria-label='Project folder']");
  await enter(join(folder, "night"));
  await visible('.chat-project[data-path$="/night"].is-here');
  await click("[data-el=input]");
  await enter("Get this project working and tested overnight.");
  await visible(action("start"));
  const plan = await text(".chat-plan");
  for (const words of ["Overnight run · up to 8 hours · up to 240 agent calls", "part of this job"]) {
    assert.ok(plan.includes(words), `${words} missing in ${plan}`);
  }
  await shot("plan");
  await click(action("start"));  // the last thing that anyone does to this run
  await has("Claude's usage limit is reached", 60000);
  await has("The work is saved. The next try is at ");
  await has("Waiting until ");
  await shot("waiting");
}

async function morning() {
  await has("The Mac restarted during this run. It went on from its last checkpoint by itself (2 of at most 3 times).", 30000);
  const beside = await page.eval(`${item(".st-hint")}.getBoundingClientRect().left >= ${item(".chat-sidebar")}.getBoundingClientRect().right`);
  assert.ok(beside, "The notice covers the sidebar");
  await shot("went-on");
  await click(".chat-groups [data-do=open-run]");
  await has("Ready to accept", 100000, ".chat-result");
  const result = await text(".chat-result");
  for (const words of ["Works now · All 6 tests that failed at the start now pass.", "Left · Nothing."]) {
    assert.ok(result.includes(words), `${words} missing in ${result}`);
  }
  const story = await text(".chat-thread");
  assert.equal(story.split("Went on by itself").length, 3, "It went on by itself twice");
  for (const words of ["Claude's usage limit is reached", "Codex's usage limit is reached"]) {
    assert.ok(story.includes(words), `${words} missing in ${story}`);
  }
  await shot("result");
}

try {
  await page.goto(url);
  await { evening, morning }[part]();
  assert.deepEqual(page.errors(), []);
} catch (error) {
  if (shots) await page.shot(join(shots, `failure-${part}.png`));
  throw error;
} finally {
  await page.close();
}
