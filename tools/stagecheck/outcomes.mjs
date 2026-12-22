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
async function shot(name) {
  console.log("Checking " + name);
  await sleep(230);
  if (shots) await page.shot(join(shots, name + ".png"));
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
    await click(input);
    await insert(test.say);
    await enter();
    if (test.ask) {
      await has(test.ask);
      const labels = await page.eval(`[...document.querySelectorAll("[data-do=clarify-choice]")]
        .filter((el) => el.getClientRects().length).map((el) => el.innerText)`);
      assert.deepEqual(labels, ["Change the project", "Just answer"]);
      assert.ok(!await shown(".chat-plan"), "Nothing is proposed before the answer");
      await shot(test.folder + "-question");
      await click(`[data-do=clarify-choice][data-index="${labels.indexOf(test.choose)}"]`);
    }
    await visible(action("start"));
    const plan = await text(".chat-plan");
    for (const part of test.plan) assert.ok(plan.includes(part), `${part} missing in ${plan}`);
    if (test.ask) assert.ok((await text(thread)).includes(test.say), "The request keeps its words");
    await shot(test.folder + "-plan");
    if (!test.end) continue;
    await click(action("start"));
    for (const part of test.during) await has(part, 60000);
    await visible(".chat-result", 60000);
    await until(async () => (await text(".chat-result")).includes(test.end[0]), test.end[0]);
    const result = await text(".chat-result");
    for (const part of test.end) assert.ok(result.includes(part), `${part} missing in ${result}`);
    await shot(test.folder + "-result");
    if (test.accept) {
      await click(action("keep"));
      await click(".st-sheet [data-do=approve-scope]");
      await has("Changes accepted");
      await shot(test.folder + "-accepted");
    } else assert.ok(!await shown(action("keep")), "A red result cannot be accepted");
  }
  assert.deepEqual(page.errors(), []);
} catch (error) {
  if (shots) await page.shot(join(shots, "failure.png"));
  throw error;
} finally {
  await page.close();
}
