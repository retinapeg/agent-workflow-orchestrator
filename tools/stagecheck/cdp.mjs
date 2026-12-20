// A tiny driver for a headless Chrome, for checking the page by hand: no packages needed.
// It starts its own Chrome with a throwaway profile, so the user's browser is never touched.
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
export const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

export async function launch({ profile, port = 9333, width = 1280, height = 860, scheme = null }) {
  const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`, "--no-first-run", "--no-default-browser-check", "--disable-gpu",
    // A blank test profile needs no OS credentials or background services.
    "--use-mock-keychain", "--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--hide-scrollbars", `--window-size=${width},${height}`, "about:blank"], { stdio: "ignore" });
  const closed = new Promise((resolve) => chrome.once("close", resolve));
  let targets = [];
  for (let attempt = 0; attempt < 60 && !targets.length; attempt += 1) {
    try { targets = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).filter((t) => t.type === "page"); }
    catch (error) { /* not up yet */ }
    if (!targets.length) await sleep(200);
  }
  if (!targets.length) { chrome.kill(); await closed; throw new Error("Chrome did not start"); }
  const socket = new WebSocket(targets[0].webSocketDebuggerUrl);
  await new Promise((done, fail) => { socket.addEventListener("open", done); socket.addEventListener("error", fail); });
  let next = 0;
  const waiting = new Map(), events = [];
  socket.addEventListener("message", (message) => {
    const data = JSON.parse(message.data);
    if (data.id && waiting.has(data.id)) {
      const { done, fail } = waiting.get(data.id);
      waiting.delete(data.id);
      if (data.error) fail(new Error(JSON.stringify(data.error))); else done(data.result);
    } else events.push(data);
  });
  const send = (method, params = {}) => new Promise((done, fail) => {
    next += 1; waiting.set(next, { done, fail }); socket.send(JSON.stringify({ id: next, method, params }));
  });
  await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
  if (scheme) await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: scheme }] });
  return {
    send,
    async goto(url, settle = 1200) { await send("Page.navigate", { url }); await sleep(settle); },
    async eval(expression) {
      const reply = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (reply.exceptionDetails) throw new Error(reply.exceptionDetails.exception?.description || reply.exceptionDetails.text);
      return reply.result.value;
    },
    async shot(file) {
      const reply = await send("Page.captureScreenshot", { format: "png" });
      writeFileSync(file, Buffer.from(reply.data, "base64"));
    },
    errors() {
      return events.filter((e) => e.method === "Runtime.exceptionThrown"
        || (e.method === "Runtime.consoleAPICalled" && e.params.type === "error")
        || (e.method === "Log.entryAdded" && e.params.entry.level === "error"))
        .map((e) => e.params.exceptionDetails?.exception?.description || e.params.entry?.text
          || JSON.stringify(e.params.args?.map((a) => a.value ?? a.description)));
    },
    async close() {
      // Chrome still writes its profile after acknowledging Browser.close.
      // Let it finish before Python removes the disposable directory.
      const stop = setTimeout(() => chrome.kill("SIGKILL"), 5000);
      try {
        if (socket.readyState === WebSocket.OPEN) await Promise.race([send("Browser.close"), closed]);
      } finally {
        await closed;
        clearTimeout(stop);
      }
    },
  };
}
