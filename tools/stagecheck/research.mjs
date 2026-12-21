// Disposable Chrome. No direct app JS calls. All dispatches come from the real controls.
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, home, port, shots] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
const runs = () => fetch(url + "api/runs").then(r => r.json());
assert.equal((await runs()).root, join(home, "runs"));
for (const item of (await (await fetch(url + "api/models")).json()).registry.providers) {
  if (item.used) assert.equal(item.path, join(home, "bin", item.id));
}
if (shots) mkdirSync(shots, {recursive:true});
const page = await launch({profile: join(home,"chrome"), port:Number(port), scheme:"dark", width:1080,height:800});
const element = s => `document.querySelector(${JSON.stringify(s)})`;
const action = id => `[data-do="${id}"]:enabled`;
const read = s => page.eval(`${element(s)}?.innerText || ""`);
const visible = s => page.eval(`Boolean(${element(s)}?.getClientRects().length)`);
async function wait(check, name, timeout = 15000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await sleep(60);
  }
  throw Error("Timeout waiting for " + name);
}
async function click(s) {
  await wait(() => visible(s), s);
  await page.eval(`${element(s)}.scrollIntoView({block:"nearest",behavior:"instant"})`);
  await sleep(70);
  const pos = await page.eval(`(()=>{const el=${element(s)}, r=el.getBoundingClientRect();
    const x=r.left+r.width/2, y=r.top+r.height/2; return el.contains(document.elementFromPoint(x,y)) ? {x,y} : null;})()`);
  assert.ok(pos, "Blocked " + s);
  for (const type of ["mousePressed","mouseReleased"]) {
    await page.send("Input.dispatchMouseEvent", {type,...pos,button:"left", clickCount:1});
  }
}
async function shot(name) {
  await sleep(250);
  if (shots) await page.shot(join(shots, name + ".png"));
}
const has = (s, value) => wait(async () => (await read(s)).includes(value), value);
const session = ".rs-session";
try {
  await page.goto(url);
  await click("[data-el=input]");
  await page.send("Input.insertText", { text: "Keep this draft untouched" });
  await click(action("research"));
  await has(".rs-ready", "4 live turns");
  await shot("setup");
  assert.equal((await runs()).runs.length, 1);
  await click(".rs-ready button:enabled");
  await has(session, "Taking a turn");
  await click(action("pause"));
  await has(session, "Paused");
  await shot("paused");
  assert.equal(await visible("[data-el=input]"),false);
  assert.equal(await visible("[data-do=view]"),false);
  await click(action("resume"));
  await has(session, "Session complete");
  await has(session, "Quiet turn");
  const list = (await runs()).runs;
  const current = list.find(r => r.research);
  assert.equal(current.calls,4);
  assert.equal(current.agents,2);
  assert.equal(current.preview,"");
  assert.equal(current.project,null);
  await shot("activity");
  await click("[data-do=research-tab][data-name=group]");
  await wait(() => visible('[data-name=group][aria-pressed=true]'), "group selected");
  await has(session, "Soft enough");
  assert.ok(!(await read(session)).includes("blue pencil"));
  await shot("chat");
  await click("[data-do=research-tab][data-name=p1]");
  await wait(() => visible('[data-name=p1][aria-pressed=true]'), "first notepad selected");
  await has(session, "blue pencil");
  await has(session, "got quieter");
  assert.ok(!(await read(session)).includes("Soft enough"));
  await shot("notepad");
  // Stage keeps unsent drafts in this window only. Return before deliberately
  // reloading the disposable test page to check durable session history.
  await click("[data-do=open-draft]");
  await wait(() => visible("[data-el=input]"), "return to draft");
  assert.equal(await page.eval(`${element("[data-el=input]")}.value`), "Keep this draft untouched");
  await click(`[data-do=open-run][data-name="${current.name}"]`);
  await has(session, "blue pencil");
  await page.send("Page.reload", {ignoreCache:true});
  await has(session, "blue pencil");
  await click("[data-do=research-tab][data-name=p2]");
  await wait(() => visible('[data-name=p2][aria-pressed=true]'), "second notepad selected");
  await has(session, "Quiet turn");
  assert.ok(!(await read(session)).includes("blue pencil"));
  await click("[data-do=open-run][data-name=parallel]");
  await wait(() => visible(action("agent-logs")), "agent logs control");
  for (const width of [860, 500]) {
    await page.send("Emulation.setDeviceMetricsOverride", {width, height:810, deviceScaleFactor:1, mobile:false});
    await sleep(180);
    assert.ok(await page.eval(`(() => {
      const button = ${element(action("agent-logs"))};
      return button.getBoundingClientRect().width >= 28 && button.scrollWidth <= button.clientWidth + 1 &&
        [...button.querySelectorAll("svg,span")].some(child => child.getClientRects().length);
    })()`), "Agent logs must show a label or icon without overflow at " + width);
  }
  await page.send("Emulation.clearDeviceMetricsOverride");
  await click(action("agent-logs"));
  await click("[data-log-agent='b1.build-1']");
  await has(".agent-events", "Retrieved note");
  await has(".agent-events", "Sent note");
  await shot("logs");
  await click("[data-log-agent='b2.build-1']");
  await has(".agent-events", "from Builder 1");
  await click(".st-sh .st-x");
  await click(action("research"));
  await click(".rs-ready button:enabled");
  await has(session, "Taking a turn");
  await click(action("stop"));
  await click(".st-pop [data-do=yes]");
  await has(session, "Stopped");
  assert.equal(await visible(action("resume")),false);
  await shot("stop");
  assert.deepEqual(page.errors(), []);
} catch (e) {
  console.error(await read("body"), page.errors());
  await shot("failure");
  throw e;
} finally {
  await page.close();
}
