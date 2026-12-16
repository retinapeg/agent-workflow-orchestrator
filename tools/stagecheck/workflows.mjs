// Exercise a scratch server from workflows.py only. No installed model can run here.
import { strict as assert } from "node:assert";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, folder, port, shots] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
const get = async (path) => (await fetch(url + "api/" + path)).json();
const before = await get("runs");
assert.equal(before.root, join(folder, "runs"));
assert.equal(before.runs.length, 0);
const models = (await get("models")).registry;
for (const tool of models.providers.filter((item) => item.used)) {
  assert.equal(tool.path, join(folder, "bin", tool.id));
}
assert.ok(models.models.some((item) => item.id === "codex:fixture"));

if (shots) mkdirSync(shots, { recursive: true });
const page = await launch({profile: join(folder, "chrome"), port: Number(port), width: 860, height: 851});
const q = JSON.stringify;
const item = (selector) => "Array.from(document.querySelectorAll(" + q(selector) + ")).find(el => el.getClientRects().length)";
async function until(test, title, timeout = 12000) {
  const end = Date.now() + timeout;
  do {
    if (await test()) return;
    await sleep(110);
  } while (Date.now() < end);
  throw new Error("Timed out waiting for " + title);
}
const visible = (selector) => until(() => page.eval("Boolean(" + item(selector) + "?.getClientRects().length)"), selector);
async function click(selector) {
  await visible(selector);
  await page.eval(item(selector) + ".click()");
  await sleep(150);
}
const action = (name) => click("[data-do=" + name + "]:enabled");
const mode = (name) => click("[data-do=mode][data-mode=" + name + "]");
const selectStep = (name) => click(".st-n[data-id='step:" + name + "']");
async function set(selector, value) {
  await visible(selector);
  const actual = await page.eval("(() => {const el=" + item(selector) + "; el.value=" + q(value) + ";el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));return el.value})()");
  assert.equal(actual, value);
  await sleep(200);
}
async function task(text) {
  await set("[data-el=input]", text);
  await page.eval("document.querySelector('[data-el=say]').requestSubmit()");
  await visible("[data-do=start]:enabled");
}
async function shot(name) {
  await sleep(220);
  if (shots) await page.shot(join(shots, name + ".png"));
}
async function finish(outcome, run = "") {
  let last;
  await until(async () => {
    const id = await page.eval("location.hash.slice(1)");
    if (!id || (run && id !== run)) return false;
    last = (await get("runs")).runs.find((item) => item.name === id);
    return last?.outcome === outcome;
  }, outcome, 20000);
  console.log(last.outcome, last.name);
  return last.name;
}

try {
  await page.send("Emulation.setDeviceMetricsOverride", {width:860,height:851,deviceScaleFactor:1,mobile:false});
  await page.goto(url);
  const version = await get("version");
  assert.ok((await page.eval(item("[data-el=version]") + ".textContent")).includes(version.commit));
  await shot("home");
  assert.equal(await page.eval("document.querySelector('[data-el=surface]').hidden"), true);
  await action("view");
  await mode("custom");
  for (const kind of ["agent", "verify", "deliver"]) {
    await action("add-step");
    await click("[data-do=add-kind][data-kind=" + kind + "]");
  }
  await action("limits");
  await set("[name=calls]", "1");
  await set("[name=context]", "none");
  await action("apply");
  await action("save-flow");
  await set("[name=name]", "review-once");
  await action("save");
  await until(async () => (await get("workflows")).workflows.some((w) => w.name === "review-once"), "workflow save");
  await action("new");
  await action("load-flow");
  await click("[data-do=load][data-name=review-once]");
  await task("Explain this fixture and request a review.");
  await shot("custom");
  await action("start");
  const id = await finish("out of budget");
  await action("resume");
  await set("[name=calls]", "2");
  await action("apply");
  await finish("passed", id);
  await action("new");
  await mode("swarm");
  await selectStep("team");
  await set("[name=layers]", "1, 2, 4");
  await click("[name=code]");
  await task("Use the teams to check an arithmetic result.");
  await action("start");
  await finish("passed");
  await shot("swarm");
  await action("new");
  await mode("continuous");
  await set("[name=repo]", join(folder, "project"));
  await set("[name=checks]", "tests=python3 test.py");
  await action("prepare");
  await selectStep("plan");
  await set("[name=model]", "claude:haiku");
  await set("[name=effort]", "low");
  await shot("inspector");
  await selectStep("review");
  await set("[name=model]", "claude:haiku");
  await action("limits");
  await set("[name=calls]", "3");
  await set("[name=protect]", "test.py");
  await action("apply");
  await task("Change number() to return 42. Preserve the existing checks.");
  await shot("continuous");
  await action("start");
  await finish("passed");
  await visible("[data-do=summary]");
  await shot("result");
  await action("summary");
  await shot("summary");
  assert.deepEqual(page.errors(), []);
} catch (error) {
  await shot("failure");
  console.log("Stage errors", page.errors());
  console.log(await page.eval("document.body.innerText.slice(-1100)"));
  console.log((await get("runs")).runs.map((r) => [r.name,r.outcome,r.reason]));
  throw error;
} finally {
  await page.close();
}
