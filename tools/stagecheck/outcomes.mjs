// Type one sentence per project, approve the plan and read what the page says at the end.
// Input goes through hit testing, so a hidden or covered control fails the exercise.
import { strict as assert } from "node:assert";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, folder, port, shots, list] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
if (shots) mkdirSync(shots, { recursive: true });
const page = await launch({ profile: join(folder, "chrome"), port: Number(port) });
const q = JSON.stringify;
const item = (s) => `[...document.querySelectorAll(${q(s)})].find(el=>el.getClientRects().length)`;
const action = (name) => `[data-do="${name}"]:enabled`;
const shown = (s) => page.eval(`Boolean(${item(s)})`);
const text = (s) => page.eval(`${item(s)}?.innerText || ""`);
const thread = ".chat-thread", input = "[data-el=input]";

async function until(test, title, timeout = 16000) {
  const end = Date.now() + timeout;
  do {
    if (await test()) return;
    await sleep(100);
  } while (Date.now() < end);
  throw new Error(`Timed out waiting for ${title}. The page shows:\n${await text(thread)}`);
}
const visible = (s, timeout) => until(() => shown(s), s, timeout);
const has = (value, timeout) =>
  until(async () => (await text(thread)).includes(value), q(value), timeout);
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
const insert = (value) => page.send("Input.insertText", { text: value });
async function enter() {
  const key = { key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...key, text: "\r" });
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...key });
  await sleep(150);
}
async function fill(field, value) {
  await click(field);
  await page.eval(`${item(field)}.select()`);
  await insert(value);
}
async function shot(name) {
  console.log("Checking " + name);
  await sleep(230);
  if (shots) await page.shot(join(shots, name + ".png"));
}

async function choices() {
  return page.eval(`[...document.querySelectorAll("[data-do=clarify-choice]")]
    .filter((el) => el.getClientRects().length).map((el) => el.innerText)`);
}
const choose = (labels, label) =>
  click(`[data-do=clarify-choice][data-index="${labels.indexOf(label)}"]`);
async function say(words) {
  await click(input);
  await insert(words);
  await enter();
}
async function ends(name, parts, accept) {
  await visible(".chat-result", 60000);
  await until(async () => (await text(".chat-result")).includes(parts[0]), parts[0], 60000);
  const result = await text(".chat-result");
  let from = 0;  // the parts have to come in this order
  for (const part of parts) {
    const at = result.indexOf(part, from);
    assert.ok(at >= 0, `${part} missing or out of order in ${result}`);
    from = at + part.length;
  }
  await shot(name + "-result");
  if (!accept) return assert.ok(!await shown(action("keep")), "A red result cannot be accepted");
  await click(action("keep"));
  await click(".st-sheet [data-do=approve-scope]");
  await has("Changes accepted");
  await shot(name + "-accepted");
}

try {
  await page.goto(url);
  for (const test of JSON.parse(list)) {
    await click(action("new"));
    await click(action("add-project"));
    await click("[aria-label='Project folder']");
    await insert(join(folder, test.folder));
    await enter();
    await visible(`.chat-project[data-path$="/${test.folder}"].is-here`);
    await say(test.say);
    if (test.ask) {
      await has(test.ask);
      const labels = await choices();
      assert.deepEqual(labels, ["Change the project", "Just answer"]);
      assert.ok(!await shown(".chat-plan"), "Nothing is proposed before the answer");
      await shot(test.folder + "-question");
      await choose(labels, test.choose);
    }
    await visible(action("start"));
    const plan = await text(".chat-plan");
    for (const part of test.plan) assert.ok(plan.includes(part), `${part} missing in ${plan}`);
    if (test.ask) assert.ok((await text(thread)).includes(test.say), "The request keeps its words");
    await shot(test.folder + "-plan");
    if (test.add) {
      // An open plan is not lost to a guess. A polite addition joins it. The page asks about
      // a message that could be a question, and keeps the plan until he chooses.
      const request = () => page.eval(`document.querySelector(".chat-request pre")?.textContent || ""`);
      await say(test.add);
      await until(async () => (await request()).endsWith(test.add), "the addition in the plan");
      await visible(action("start"));
      await say(test.unsure);
      await has("Add this to the open plan, or just answer?");
      const labels = await choices();
      assert.deepEqual(labels, ["Add it to the plan", "Just answer"]);
      assert.equal(await request(), `${test.say}\n\n${test.add}`, "The plan waits unchanged");
      await shot(test.folder + "-open-plan");
      await choose(labels, "Add it to the plan");
      await until(async () => (await request()).endsWith(test.unsure), "his choice in the plan");
      await visible(action("start"));
    }
    if (!test.end) continue;
    if (test.calls) {
      await click(action("limits"));
      await fill(".st-pop [name=calls]", test.calls);
      await click(".st-pop " + action("apply"));
      await until(async () => (await text(".chat-plan")).includes(test.calls + " calls"), "the lower limit");
      await visible(action("start"));
    }
    await click(action("start"));
    for (const part of test.during) await has(part, 60000);
    await ends(test.folder, test.end, test.accept);
    if (test.resume) assert.equal(await text(action("resume")), test.resume);
    if (test.raise) {
      const [low, enough] = test.raise;
      await click(action("resume"));
      await fill(".st-pop [name=calls]", low);
      await click(".st-pop " + action("apply"));
      await until(async () => (await text(".st-pop [role=alert]")).includes(`Enter at least ${enough}.`), "the refusal");
      await shot(test.folder + "-raise");
      await fill(".st-pop [name=calls]", enough);
      await click(".st-pop " + action("apply"));
      await has("Resumed from checkpoint", 60000);
      await ends(test.folder + "-resumed", ["Ready to accept"], true);
    }
    if (test.again) {
      await click(action("plan-again"));
      await visible(action("start"));
      assert.ok((await text(".chat-plan")).includes("part of this job"));
      assert.ok((await text(thread)).includes(test.say), "The new plan keeps the request");
      await shot(test.folder + "-again");
    }
    if (test.type) {
      // Words such as "go ahead" are not permission. The page asks, and he can refuse.
      await say(test.type);
      await has(test.asks);
      const labels = await choices();
      assert.deepEqual(labels, ["Allow for one run", "I will write it"]);
      await shot(test.folder + "-asked");
      await choose(labels, "I will write it");
      await until(async () => !(await choices()).length, "the question to close");
      assert.ok(!await shown(action("start")), "A refusal proposes nothing");
    }
    if (test.allow) {
      await click(action("preview-owner"));
      await visible(action("start"));
      await has(test.allow);
      await shot(test.folder + "-allowed");
      await click(action("start"));
      await ends(test.folder + "-allowed", ["Ready to accept"], true);
      // The permission covered that run. The same request from the menu asks again.
      await click(action("more"));
      await click(".st-pop " + action("again"));
      await visible(action("start"));
      const copied = await text(thread);
      assert.ok(copied.includes(test.say) && !copied.includes("Owner work allowed"), copied);
    }
  }
  assert.deepEqual(page.errors(), []);
} catch (error) {
  if (shots) await page.shot(join(shots, "failure.png"));
  throw error;
} finally {
  await page.close();
}
