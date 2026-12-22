import assert from "node:assert/strict";
import { test } from "node:test";

import { createRun, feed } from "../../src/agent_arena/stage/graph.mjs";
import { timelineHTML } from "../../src/agent_arena/stage/timeline.mjs";

let seq = 0;
const event = (kind, extra = {}) => ({ time: "2026-01-01T00:00:00Z", agent: "run", kind, seq: ++seq, ...extra });
const note = { id: "n", kind: "note", to: "all", value: "Accept tabs too.", time: "2026-01-01T00:00:00Z" };
const shown = (receipts, live = false, end = true) => {
  const run = createRun("r");
  for (const e of [event("run_started", { mode: "flow" }), ...receipts,
    ...(end ? [event("run_finished", { ok: true, state: "passed" })] : [])]) feed(run, e);
  return timelineHTML(run, [note], live);
};

test("an approval, a plan or a report is not shown as a reply to a note", () => {
  for (const [type, message, raw] of [
    ["review", "Approved. approved", '{"approved": true, "findings": []}'],
    ["plan", '{"parts": []}', '{"parts": []}'],
    ["build", "I added client() to client.py.", undefined],
  ]) {
    const html = shown([event("note", { re: "n", seat: "m", step: type, state: "answered", evidence: { type }, raw, message })]);
    assert.match(html, /Received your note/);
    assert.doesNotMatch(html, /Replied to your note|approved the change|parts|I added client/);
  }
  const html = shown([event("note", { re: "n", seat: "m", step: "review", state: "answered",
    evidence: { type: "review" }, raw: '{"approved": true, "reply": "Tabs work."}', message: "Tabs work." })]);
  assert.match(html, /Replied to your note[\s\S]*Tabs work\./);
});

test("a note says beneath itself what became of it", () => {
  const sentence = "Not used: the run ended before a builder could act on it";
  const html = shown([event("note", { re: "n", seat: "all", state: "missed", message: sentence })]);
  assert.match(html, new RegExp(`Accept tabs too\\.[\\s\\S]*Steering note · ${sentence}`));
  assert.equal(html.split(sentence).length, 2);
  assert.match(shown([], true, false), /It cannot change models, team, limits or steps/);
});
