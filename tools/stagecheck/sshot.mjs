// Look at the real stage: node sshot.mjs --url http://127.0.0.1:8790/stage#run --steps steps.json [--w 1280 --h 820] [--scheme dark]
// A step: {"eval": "js", "wait": ms, "out": "/abs.png", "click": "css selector", "type": "text", "key": "Enter"}
import { readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";
const args = {};
for (let i = 2; i < process.argv.length; i += 2) args[process.argv[i].replace(/^--/, "")] = process.argv[i + 1];
const width = Number(args.w || 1280), height = Number(args.h || 820);
const steps = JSON.parse(args.steps.trim().startsWith("[") ? args.steps : readFileSync(args.steps, "utf8"));
const page = await launch({ profile: args.profile || join(tmpdir(), "stagecheck-profile"), port: Number(args.port || 9371), width, height, scheme: args.scheme || "dark" });
try {
  await page.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: Number(args.dpr || 1), mobile: false });
  await page.goto(args.url, 1500);
  for (const [index, step] of steps.entries()) {
    if (step.click) {
      const ok = await page.eval(`(() => { const el = document.querySelector(${JSON.stringify(step.click)}); if (!el) return false; const r = el.getBoundingClientRect(); const o = {bubbles: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, button: 0, pointerId: 1}; el.dispatchEvent(new PointerEvent("pointerdown", o)); el.dispatchEvent(new PointerEvent("pointerup", o)); el.click(); return true; })()`);
      if (!ok) console.log(`step ${index + 1}: NOTHING MATCHES ${step.click}`);
    }
    if (step.type !== undefined) await page.eval(`(() => { const el = document.querySelector("[data-el=input]"); el.focus(); el.value = ${JSON.stringify(step.type)}; el.dispatchEvent(new Event("input", {bubbles: true})); })()`);
    if (step.key === "Enter") await page.eval(`document.querySelector("[data-el=say]").requestSubmit()`);
    if (step.eval) {
      try { const value = await page.eval(step.eval); if (value !== undefined && value !== null) console.log(`step ${index + 1}: ${typeof value === "string" ? value : JSON.stringify(value)}`); }
      catch (error) { console.log(`step ${index + 1}: EVAL FAILED: ${error.message.split("\n")[0]}`); }
    }
    await sleep(step.wait === undefined ? 700 : step.wait);
    if (step.out) { const reply = await page.send("Page.captureScreenshot", { format: "png" }); writeFileSync(step.out, Buffer.from(reply.data, "base64")); console.log(`saved ${step.out}`); }
  }
  const errors = page.errors();
  console.log(errors.length ? "PAGE ERRORS:\n  " + errors.slice(0, 10).map((e) => String(e).split("\n")[0]).join("\n  ") : "no page errors");
} catch (error) { console.log("FAILED: " + error.message); } finally { await page.close(); }
