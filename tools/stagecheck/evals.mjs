// Click only visible, unobstructed controls on a private loopback Stage server.
import { strict as assert } from "node:assert";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, home, port, shots] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
const get = async (route) => (await fetch(url + "api/" + route)).json();
assert.equal((await get("runs")).root, join(home, "runs"));
const version = await get("version");
const page = await launch({profile: join(home, "chrome"), port: Number(port), scheme: "light"});
if (shots) mkdirSync(shots, {recursive: true});
const item = (s) => `document.querySelector(${JSON.stringify(s)})`;
const read = (s) => page.eval(`${item(s)}?.innerText || ""`);
async function until(test, reason) {
  const end = Date.now() + 60000;
  do {
    if (await test()) return;
    await sleep(120);
  } while (Date.now() < end);
  throw new Error("Timed out waiting for " + reason);
}
const has = (s, text) => until(async () => (await read(s)).toLowerCase().includes(text.toLowerCase()), text);
async function click(selector) {
  await until(() => page.eval(`!!${item(selector)}?.getClientRects().length`), selector);
  await page.eval(`${item(selector)}.scrollIntoView({block:"nearest",behavior:"instant"})`);
  await sleep(160);
  const at = await page.eval(`(() => {
    const el = ${item(selector)}, r = el.getBoundingClientRect(), x = r.x+r.width/2, y = r.y+r.height/2;
    return el.contains(document.elementFromPoint(x,y)) && !el.disabled ? {x,y} : null;
  })()`);
  assert.ok(at, selector + " obstructed");
  for (const type of ["mousePressed","mouseReleased"]) {
    await page.send("Input.dispatchMouseEvent", {type,...at,button:"left",clickCount:1});
  }
  await sleep(220);
}
const ev = (name) => click(`[data-ev="${name}"]`);
const press = (name) => click(`[data-do="${name}"]`);
const submit = () => click(".ev [type=submit]");
const shot = async (name) => {
  console.log("Checking", name);
  if (shots) await page.shot(join(shots, name + ".png"));
};
try {
  await page.goto(url);
  await has("[data-el=version]", version.commit);
  console.log("Stage version", await read("[data-el=version]"), version.python_source_sha256);
  await click("[data-el=input]");
  const draft = "This unsent draft must stay here.";
  await page.send("Input.insertText", {text:draft});
  await shot("sidebar");
  await press("open-evals");
  await has(".ev", "12 trials");
  await shot("setup");
  await submit();
  await has(".ev", "running");
  await shot("progress");
  await has(".ev h4", "completed");
  await shot("scores");
  const first = (await get("evals")).batch;
  assert.equal(first.stats.n, 4);
  assert.equal(first.stats.arms.orchestrator.recovered, 1);
  assert.equal(first.stats.arms.orchestrator.safe_holds, 1);
  assert.equal(first.stats.arms.codex.scope, 1);
  assert.ok(first.trials.every((r) => r.dispatches.length > 0));
  await click('[data-part="protocol"] > summary');
  await click('[data-part="task-0"] > summary');
  await has(".ev-task", "Approved paths");
  await click('[data-part="protocol"] > summary');
  await click('[data-part="trials"] > summary');
  await click('[data-part="trial-3"] > summary');
  await has(".ev-row[open]", "planner.py");
  await page.eval(`${item(".ev-row[open]")}.scrollIntoView({block:"center"})`);
  await shot("evidence");
  await ev("live");
  await has(".ev", "No live results");
  assert.ok(!await page.eval(`!!${item(".ev form")}`));
  await shot("live-empty");
  await ev("offline");
  await has(".ev h4","completed");
  await ev("new");
  await submit();
  await has(".ev", "running");
  await has(".ev h4","completed");
  const second = (await get("evals")).batch;
  assert.notEqual(second.plan.panel[1].key, first.plan.panel[1].key);
  assert.equal(second.stats.n,4);
  await page.send("Emulation.setEmulatedMedia", {features:[{name:"prefers-color-scheme",value:"dark"}]});
  await click(`[data-key="${first.plan.id}"]`);
  await page.eval(`${item(".ev-history")}.scrollIntoView({block:"center"})`);
  await shot("trends");
  await page.send("Emulation.setDeviceMetricsOverride",{width:560,height:720,deviceScaleFactor:1,mobile:false});
  await page.eval(`${item(".ev-table")}.scrollIntoView({block:"center"})`);
  assert.ok(await page.eval(`${item(".ev-table")}.scrollWidth <= ${item(".ev-table")}.clientWidth`));
  await shot("narrow-results");
  await ev("new");
  await click("[name=schedule]");
  await click("[name=delay_minutes]");
  await page.send("Input.dispatchKeyEvent", {type:"keyDown",key:"ArrowUp",windowsVirtualKeyCode:38});
  await page.send("Input.dispatchKeyEvent", {type:"keyUp",key:"ArrowUp",windowsVirtualKeyCode:38});
  await sleep(300);
  await shot("narrow-schedule");
  await submit();
  await has(".ev h4","waiting");
  await ev("stop");
  await has(".ev h4","stopped");
  await shot("stopped");
  await click(".st-sheet .st-x");
  assert.equal(await page.eval(`${item("[data-el=input]")}.value`), draft);
  assert.deepEqual((await get("runs")).runs, []);
  assert.deepEqual((await get("evals?mode=live")).history, []);
  assert.deepEqual(page.errors(), []);
} catch (error) {
  await shot("error");
  console.error((await read("body")).slice(-1200), page.errors());
  throw error;
} finally {
  await page.close();
}
