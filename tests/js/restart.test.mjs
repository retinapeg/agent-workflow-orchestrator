import assert from "node:assert/strict";
import { test } from "node:test";
import { createRun, feed } from "../../src/agent_arena/stage/graph.mjs";
import { timelineHTML } from "../../src/agent_arena/stage/timeline.mjs";

const time = "2026-12-01T01:00:00+00:00";
const spec = { task: "Fix it", nodes: [{ id: "build", kind: "build" }], edges: [], limits: { minutes: 480, calls: 240 } };

function timeline(resumed) {
  const run = createRun("run");
  feed(run, { agent: "run", kind: "run_started", mode: "flow", task: "Fix it", spec, seq: 1, time });
  feed(run, { agent: "run", kind: "run_resumed", limits: spec.limits, seq: 2, time, ...resumed });
  return timelineHTML(run, [], true);
}

test("the timeline tells a run that went on by itself from one that he resumed", () => {
  const message = "The Mac restarted during this run. It went on from its last checkpoint by itself (1 of at most 3 times).";
  const alone = timeline({ automatic: 1, why: "restart", message });
  assert.match(alone, /<strong>Went on by itself<\/strong>/);
  assert.ok(alone.includes(message));
  assert.match(timeline({}), /<strong>Resumed from checkpoint<\/strong>/);
});
